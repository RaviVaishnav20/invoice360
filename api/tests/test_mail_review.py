"""Searching Gmail 50 emails at a time (S-31.1, architecture §8.3): presets and date ranges, paging
with the saved token, reading messages and attachments, idempotent pages, quota back-off,
isolation and the admin. Gmail is never called: `FakeGmail` answers instead."""

import base64
import datetime as dt
import email.utils
import json
import uuid
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.config import APP_ADMIN_ROLE, get_settings
from app.crypto import encrypt
from app.db import get_engine, user_session
from app.google import mail_router, review, tasks
from app.google.gmail import (
    COST_MESSAGE,
    MAX_BODY_CHARS,
    MESSAGES_URL,
    GmailRateLimited,
    QuotaBudget,
    dmarc_pass,
    parse_message,
)
from app.google.oauth import TOKEN_URL, GoogleError
from app.google.search import (
    NO_PROMOTIONS,
    SearchError,
    build_query,
    months_before,
    presets,
)
from app.models import (
    ConnectedAccount,
    ConnectionStatus,
    MailMessage,
    MailReviewSession,
    User,
    UserRole,
)
from app.redis_client import get_redis
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated

TODAY = dt.date(2026, 12, 23)
ACCESS = "ya29.access-Gm4il"
REFRESH = "1//refresh-Gm4il"
SECRET_BODY = "Card ending 4242, amount AED 199.00"  # noqa: S105 - must never be logged


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


AES_256: int = pymupdf.PDF_ENCRYPT_AES_256  # type: ignore[attr-defined]  # set at import time


def pdf_bytes(*, encrypted: bool) -> bytes:
    with pymupdf.open() as doc:
        doc.new_page()
        if encrypted:
            return bytes(doc.tobytes(encryption=AES_256, user_pw="1234", owner_pw="owner-5678"))
        return bytes(doc.tobytes())


PLAIN_PDF = pdf_bytes(encrypted=False)
LOCKED_PDF = pdf_bytes(encrypted=True)


def gmail_auth(sender: str, dmarc: str = "pass") -> dict[str, str]:
    """The `Authentication-Results` header Gmail adds to mail from `sender` (S-36.7)."""
    domain = email.utils.parseaddr(sender)[1].rpartition("@")[2].lower()
    return {
        "name": "Authentication-Results",
        "value": (
            f"mx.google.com; dkim=pass header.i=@{domain}; spf=pass smtp.mailfrom={domain}; "
            f"dmarc={dmarc} (p=REJECT sp=REJECT dis=NONE) header.from={domain}"
        ),
    }


def gmail_message(index: int) -> dict[str, Any]:
    """Message `m000`... : every third has a PDF (every sixth an encrypted one), every fifth an
    HTML body only."""
    message_id = f"m{index:03d}"
    parts: list[dict[str, Any]] = []
    if index % 5 == 0:
        markup = "<html><style>p{}</style><script>x()</script><p>Order <b>#42</b></p></html>"
        parts.append({"mimeType": "text/html", "body": {"data": b64(markup.encode())}})
    else:
        parts.append(
            {
                "mimeType": "text/plain",
                "headers": [{"name": "Content-Type", "value": 'text/plain; charset="utf-8"'}],
                "body": {"data": b64(f"Thanks for your order {index}.\n{SECRET_BODY}".encode())},
            }
        )
    if index % 3 == 0:
        data = LOCKED_PDF if index % 6 == 0 else PLAIN_PDF
        parts.append(
            {
                "mimeType": "application/pdf",
                "filename": f"invoice-{index}.pdf",
                "body": {"attachmentId": f"att{index:03d}", "size": len(data)},
            }
        )
    return {
        "id": message_id,
        "threadId": f"t{index:03d}",
        "snippet": "Your order &#39;42&#39; is confirmed",
        "internalDate": str(int(dt.datetime(2026, 11, 1, tzinfo=dt.UTC).timestamp() * 1000)),
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [
                {"name": "From", "value": f"Shop {index} <Billing@Shop{index}.ae>"},
                {"name": "Subject", "value": f"Your invoice {index}"},
                gmail_auth(f"Billing@Shop{index}.ae"),
            ],
            "parts": parts,
        },
    }


class FakeGmail:
    """Google's token endpoint and Gmail's list, message and attachment calls."""

    def __init__(self, total: int = 120) -> None:
        self.messages = [gmail_message(i) for i in range(total)]
        self.lists: list[dict[str, str]] = []  # the query of every list call
        self.urls: list[str] = []
        self.errors: list[GoogleError] = []  # raised by the next Gmail calls, in order
        self.refresh_error: GoogleError | None = None

    def post_form(self, url: str, form: dict[str, str]) -> dict[str, Any]:
        assert url == TOKEN_URL and form["refresh_token"] == REFRESH
        if self.refresh_error is not None:
            raise self.refresh_error
        return {"access_token": ACCESS}

    def get_json(self, url: str, bearer: str, max_bytes: int = 0) -> dict[str, Any]:
        assert bearer == ACCESS
        self.urls.append(url)
        if self.errors:
            raise self.errors.pop(0)
        parts = urlsplit(url)
        path = parts.path.removeprefix(urlsplit(MESSAGES_URL).path)
        if path == "":
            query = {k: v[0] for k, v in parse_qs(parts.query).items()}
            self.lists.append(query)
            start = int(query.get("pageToken", "page-0").removeprefix("page-"))
            size = int(query["maxResults"])
            chunk = self.messages[start : start + size]
            answer: dict[str, Any] = {
                "messages": [{"id": m["id"], "threadId": m["threadId"]} for m in chunk],
                "resultSizeEstimate": len(self.messages) + 7,  # Gmail only estimates
            }
            if start + size < len(self.messages):
                answer["nextPageToken"] = f"page-{start + size}"
            return answer
        segments = path.strip("/").split("/")
        index = int(segments[0].removeprefix("m"))
        if len(segments) == 1:
            assert parse_qs(parts.query) == {"format": ["full"]}
            return self.messages[index]
        assert segments[1] == "attachments"
        data = LOCKED_PDF if index % 6 == 0 else PLAIN_PDF
        return {"size": len(data), "data": b64(data)}


class FakeTime:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0
        self.slept: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeTime:
    fake = FakeTime()
    monkeypatch.setattr(review, "_sleep", fake.sleep)
    monkeypatch.setattr(review, "_clock", fake.time)
    return fake


@pytest.fixture
def gmail(monkeypatch: pytest.MonkeyPatch, clock: FakeTime) -> Iterator[FakeGmail]:
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "1234-test.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "GOCSPX-test-secret")
    monkeypatch.setenv(
        "GOOGLE_REDIRECT_URI", "https://invoices.example.com/api/oauth/google/callback"
    )
    get_settings.cache_clear()
    fake = FakeGmail()
    monkeypatch.setattr(tasks, "make_http", lambda: fake)
    monkeypatch.setattr(mail_router, "today", lambda *_: TODAY)
    # One page per search, as these tests expect; `load_ahead` turns S-31.5's loading ahead on.
    monkeypatch.setattr(tasks, "LOAD_AHEAD", False)
    # Processing doesn't import the emails; `importing` turns S-32.1's import on.
    monkeypatch.setattr(tasks, "IMPORT_PROCESSED", False)
    yield fake
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture
def load_ahead(gmail: FakeGmail, monkeypatch: pytest.MonkeyPatch) -> FakeGmail:
    """The next page loads in the background once the page in view is read (S-31.5)."""
    monkeypatch.setattr(tasks, "LOAD_AHEAD", True)
    return gmail


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db, email="asha@example.com", name="Asha")


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


@pytest.fixture
def ben_client(ben: User) -> Iterator[TestClient]:
    with signed_in(ben.email) as client:
        yield client


def connect(user_id: uuid.UUID, email: str = "asha.gmail@gmail.com") -> uuid.UUID:
    with user_session(user_id) as db:
        row = ConnectedAccount(
            user_id=user_id,
            provider="google",
            email=email,
            encrypted_refresh_token=encrypt(REFRESH),
            scopes="https://www.googleapis.com/auth/gmail.readonly",
            status="connected",
        )
        db.add(row)
        db.commit()
        return row.id


@pytest.fixture
def account(asha: User) -> uuid.UUID:
    return connect(asha.id)


def search(client: TestClient, account_id: uuid.UUID, **body: Any) -> dict[str, Any]:
    payload = {"account_id": str(account_id), "preset": "all_bills", "date_range": "12m"} | body
    response = client.post("/mail/sessions", json=payload)
    assert response.status_code == 202, response.text
    session_id = response.json()["id"]
    return dict(client.get(f"/mail/sessions/{session_id}").json())


def page(client: TestClient, session_id: str, number: int) -> dict[str, Any]:
    response = client.get(f"/mail/sessions/{session_id}/pages/{number}")
    assert response.status_code == 200, response.text
    return dict(response.json())


def stored(user_id: uuid.UUID) -> list[MailMessage]:
    with user_session(user_id) as db:
        return list(db.scalars(select(MailMessage).order_by(MailMessage.gmail_message_id)))


# --- Presets and date ranges ---


def test_all_bills_last_12_months_query() -> None:
    query = build_query("all_bills", "12m", None, TODAY)
    assert query.endswith(" after:2025/12/23")
    for term in ("category:purchases", "invoice", "receipt", '"tax invoice"', "فاتورة"):
        assert term in query
    assert "has:attachment filename:pdf" in query
    assert "from:(" in query  # known senders of the other presets
    for domain in ("emirates.com", "amazon.ae", "noon.com", "dewa.gov.ae", "hdfcbank.net"):
        assert domain in query
    assert query.count("amazon.ae") == 1


def test_presets_and_ranges() -> None:
    travel = build_query("travel", "3y", None, TODAY)
    assert "flydubai.com" in travel and "amazon.ae" not in travel
    assert travel.endswith(" after:2023/12/23")
    assert "after:" not in build_query("statements", "all", None, TODAY)
    assert build_query("custom", "12m", "  from:noon.com   invoice ", TODAY) == (
        "(from:noon.com invoice) after:2025/12/23"
    )


def test_every_preset_leaves_promotions_out_but_keeps_misfiled_bills() -> None:
    assert "-category:promotions" in NO_PROMOTIONS
    for kept in ("category:purchases", "has:attachment filename:pdf"):
        assert f"OR {kept}" in NO_PROMOTIONS or f"OR ({kept})" in NO_PROMOTIONS
    for key in presets().presets:
        if key == "custom":
            continue
        # Applied to the whole search, not to one of its alternatives.
        query = build_query(key, "all", None, TODAY)
        what = query.split(" after:")[0]
        assert what.endswith(f") {NO_PROMOTIONS}")
        assert query.count("-category:promotions") == 1
    # What the user typed is searched as it is.
    assert build_query("custom", "all", "sale", TODAY) == "(sale)"


MARCH_1_DUBAI = 1772308800  # 2026-03-01 00:00 in Dubai (UTC+4)
MAY_1_DUBAI = 1777579200  # 2026-05-01 00:00 in Dubai


def test_custom_dates_cover_both_days_in_dubai_time() -> None:
    dates = {"date_from": dt.date(2026, 3, 1), "date_to": dt.date(2026, 4, 30)}
    query = build_query("all_bills", "custom", None, TODAY, **dates)
    assert query.endswith(f") {NO_PROMOTIONS} after:{MARCH_1_DUBAI} before:{MAY_1_DUBAI}")
    # With the user's own search, and on a single day.
    assert build_query("custom", "custom", "from:dewa.gov.ae", TODAY, **dates) == (
        f"(from:dewa.gov.ae) after:{MARCH_1_DUBAI} before:{MAY_1_DUBAI}"
    )
    one_day = build_query("custom", "custom", "x", TODAY, date_from=TODAY, date_to=TODAY).split(
        " after:"
    )[1]
    after, before = (int(part.removeprefix("before:")) for part in one_day.split())
    assert before - after == 24 * 60 * 60
    # Already tomorrow in Dubai while it is still today in UTC.
    tomorrow = TODAY + dt.timedelta(days=1)
    assert build_query("custom", "custom", "x", TODAY, date_from=tomorrow, date_to=tomorrow)
    # A preset with a start date of its own keeps it.
    assert build_query("airline_emails", "custom", None, TODAY).endswith(" after:2017/01/01")


@pytest.mark.parametrize(
    ("date_from", "date_to", "detail"),
    [
        (None, dt.date(2026, 4, 30), "Choose the from and to dates."),
        (dt.date(2026, 3, 1), None, "Choose the from and to dates."),
        (
            dt.date(2026, 5, 1),
            dt.date(2026, 4, 30),
            "The from date must be on or before the to date.",
        ),
        (
            TODAY + dt.timedelta(days=2),
            TODAY + dt.timedelta(days=3),
            "The from date can't be in the future.",
        ),
    ],
)
def test_bad_custom_dates_are_refused(
    date_from: dt.date | None, date_to: dt.date | None, detail: str
) -> None:
    with pytest.raises(SearchError, match=detail):
        build_query("all_bills", "custom", None, TODAY, date_from=date_from, date_to=date_to)


def test_months_before_keeps_to_real_days() -> None:
    assert months_before(dt.date(2028, 2, 29), 12) == dt.date(2027, 2, 28)
    assert months_before(dt.date(2026, 3, 31), 1) == dt.date(2026, 2, 28)
    assert months_before(dt.date(2026, 1, 15), 36) == dt.date(2023, 1, 15)


def test_presets_are_listed(gmail: FakeGmail, asha_client: TestClient) -> None:
    answer = asha_client.get("/mail/presets").json()
    keys = [p["key"] for p in answer["presets"]]
    assert keys == [
        "all_bills",
        "travel",
        "shopping",
        "payments",
        "statements",
        "airline_emails",
        "custom",
    ]
    assert [r["key"] for r in answer["date_ranges"]] == ["12m", "3y", "all", "custom"]


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"preset": "nope"}, "Unknown search."),
        ({"date_range": "5y"}, "Unknown date range."),
        ({"preset": "custom"}, "Enter what to search for."),
        ({"date_range": "custom"}, "Choose the from and to dates."),
        (
            {"date_range": "custom", "date_from": "2026-05-01", "date_to": "2026-03-01"},
            "The from date must be on or before the to date.",
        ),
    ],
)
def test_bad_searches_are_refused(
    gmail: FakeGmail,
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
    body: dict[str, str],
    detail: str,
) -> None:
    payload = {"account_id": str(account), "preset": "all_bills", "date_range": "12m"} | body
    response = asha_client.post("/mail/sessions", json=payload)
    assert response.status_code == 422
    assert response.json()["detail"] == detail
    with user_session(asha.id) as db:
        assert db.scalars(select(MailReviewSession)).all() == []


def test_a_custom_date_search_sends_the_dates_to_gmail(
    gmail: FakeGmail, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(
        asha_client,
        account,
        date_range="custom",
        date_from="2026-03-01",
        date_to="2026-04-30",
    )
    assert session["date_range"] == "custom"
    assert session["query"].endswith(f" after:{MARCH_1_DUBAI} before:{MAY_1_DUBAI}")
    assert gmail.lists[0]["q"] == session["query"]


# --- Pages of 50 ---


def test_all_bills_last_12_months_pages_through_the_results(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    assert session["status"] == "ready"
    assert session["page_no"] == 1
    assert session["estimate"] == 127
    assert session["has_more"] is True
    assert gmail.lists[0]["maxResults"] == "50"
    assert gmail.lists[0]["q"] == build_query("all_bills", "12m", None, TODAY)
    assert "pageToken" not in gmail.lists[0]

    first = page(asha_client, session["id"], 1)
    assert [m["gmail_message_id"] for m in first["messages"]] == [f"m{i:03d}" for i in range(50)]
    with user_session(asha.id) as db:
        saved = db.get(MailReviewSession, uuid.UUID(session["id"]))
        assert saved is not None and saved.next_page_token == "page-50"  # noqa: S105

    # Page 2 continues where page 1 ended.
    response = asha_client.post(f"/mail/sessions/{session['id']}/next")
    assert response.status_code == 202, response.text
    assert gmail.lists[1]["pageToken"] == "page-50"
    second = page(asha_client, session["id"], 2)
    assert [m["gmail_message_id"] for m in second["messages"]] == [
        f"m{i:03d}" for i in range(50, 100)
    ]

    # The last page has 20, and nothing follows.
    last = asha_client.post(f"/mail/sessions/{session['id']}/next").json()
    assert (last["page_no"], last["has_more"]) == (3, False)
    assert len(page(asha_client, session["id"], 3)["messages"]) == 20
    again = asha_client.post(f"/mail/sessions/{session['id']}/next")
    assert again.status_code == 409
    assert len(stored(asha.id)) == 120
    assert asha_client.get(f"/mail/sessions/{session['id']}/pages/4").status_code == 404


def test_a_message_is_read_with_its_attachments(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    messages = {m["gmail_message_id"]: m for m in page(asha_client, session["id"], 1)["messages"]}
    three = messages["m003"]
    assert three["from_name"] == "Shop 3"
    assert three["from_email"] == "billing@shop3.ae"
    assert three["subject"] == "Your invoice 3"
    assert three["snippet"] == "Your order '42' is confirmed"
    assert three["sent_at"].startswith("2026-11-01T00:00:00")
    assert three["attachments"] == [
        {
            "filename": "invoice-3.pdf",
            "mime_type": "application/pdf",
            "size": len(PLAIN_PDF),
            "encrypted": False,
        }
    ]
    assert messages["m006"]["attachments"][0]["encrypted"] is True
    assert messages["m001"]["attachments"] == []
    assert "body_text" not in three  # never sent to the browser here

    rows = {row.gmail_message_id: row for row in stored(asha.id)}
    assert rows["m001"].body_text == f"Thanks for your order 1.\n{SECRET_BODY}"
    assert rows["m005"].body_text == "Order #42"  # HTML only: text, no script or style
    # Only the PDFs' attachments were downloaded.
    downloaded = [u for u in gmail.urls if "/attachments/" in u]
    assert len(downloaded) == len([i for i in range(50) if i % 3 == 0])


def test_parsing_handles_encoded_headers_small_inline_pdfs_and_long_bodies() -> None:
    raw = gmail_message(1)
    raw["payload"]["headers"] = [
        {"name": "From", "value": "=?utf-8?b?2YbZiNmG?= <bills@noon.com>"},
        {"name": "Subject", "value": "=?utf-8?q?Tax_invoice_=E2=84=96_123?="},
    ]
    raw["payload"]["parts"][0]["body"]["data"] = b64(("word " * 10_000).encode())
    raw["payload"]["parts"].append(
        {
            "mimeType": "application/octet-stream",
            "filename": "bill.PDF",
            "body": {"data": b64(LOCKED_PDF), "size": len(LOCKED_PDF)},
        }
    )
    message = parse_message(raw)
    assert message.from_name == "نون" and message.from_email == "bills@noon.com"
    assert message.subject == "Tax invoice \u2116 123"
    assert message.body_text is not None and len(message.body_text) == MAX_BODY_CHARS
    [attachment] = message.attachments
    assert attachment.is_pdf and attachment.attachment_id is None and attachment.data == LOCKED_PDF


SENDER = "bills@noon.com"
GMAIL_PASS = gmail_auth(SENDER)["value"]


@pytest.mark.parametrize(
    ("values", "sender", "verified"),
    [
        ([GMAIL_PASS], SENDER, True),
        ([GMAIL_PASS.upper()], SENDER, True),
        ([GMAIL_PASS], "Bills@NOON.com", True),
        ([], SENDER, False),
        ([gmail_auth(SENDER, dmarc="fail")["value"]], SENDER, False),
        ([gmail_auth(SENDER, dmarc="none")["value"]], SENDER, False),
        # DMARC passed for another domain than the From address's.
        ([gmail_auth("x@evil.com")["value"]], SENDER, False),
        # Only Gmail's own header counts, and Gmail's is the first.
        ([GMAIL_PASS.replace("mx.google.com", "mx.evil.com")], SENDER, False),
        ([gmail_auth(SENDER, dmarc="fail")["value"], GMAIL_PASS], SENDER, False),
        ([GMAIL_PASS], None, False),
        (["mx.google.com; dkim=pass header.i=@noon.com; spf=pass"], SENDER, False),
    ],
)
def test_the_sender_is_verified_only_by_gmails_dmarc_pass(
    values: list[str], sender: str | None, verified: bool
) -> None:
    headers: list[dict[str, Any]] = [{"name": "Authentication-Results", "value": v} for v in values]
    assert dmarc_pass(headers, sender) is verified


def test_a_parsed_message_says_whether_its_sender_is_verified() -> None:
    raw = gmail_message(1)
    assert parse_message(raw).sender_verified
    raw["payload"]["headers"] = raw["payload"]["headers"][:2]  # no Authentication-Results
    assert not parse_message(raw).sender_verified


def test_a_page_is_never_saved_twice(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    lists = len(gmail.lists)
    # The same task delivered again finds the page done.
    tasks.fetch_page_task(str(asha.id), session["id"])
    assert len(gmail.lists) == lists
    assert len(stored(asha.id)) == 50

    # A decision is kept, and its body isn't cached again, when a new search lists the email.
    with user_session(asha.id) as db:
        row = db.scalars(select(MailMessage).where(MailMessage.gmail_message_id == "m001")).one()
        row.decision, row.body_text = "skipped", None
        db.commit()
    other = search(asha_client, account, preset="shopping")
    rows = {row.gmail_message_id: row for row in stored(asha.id)}
    assert len(rows) == 50
    assert rows["m001"].decision == "skipped" and rows["m001"].body_text is None
    assert rows["m002"].body_text is not None
    assert str(rows["m001"].session_id) == other["id"]


def test_another_account_keeps_its_own_copy(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    second = connect(asha.id, "asha.work@gmail.com")
    search(asha_client, account)
    search(asha_client, second)
    assert len(stored(asha.id)) == 100


# --- Quota and failures ---


def _limited(
    status: int, reason: str | None = None, retry_after: float | None = None
) -> GoogleError:
    reasons = frozenset({reason}) if reason else frozenset()
    return GoogleError("limited", reasons, status=status, retry_after=retry_after)


def test_rate_limits_are_backed_off_and_retried(
    gmail: FakeGmail, clock: FakeTime, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    gmail.errors = [
        _limited(429),
        _limited(403, "userRateLimitExceeded", retry_after=7),
        _limited(503),
    ]
    session = search(asha_client, account)
    assert session["status"] == "ready" and session["page_no"] == 1
    assert len(clock.slept) == 3
    assert 1 <= clock.slept[0] < 2
    assert clock.slept[1] == 7  # Google's Retry-After
    assert 4 <= clock.slept[2] < 5
    assert len(stored(asha.id)) == 50


def test_giving_up_after_five_tries_fails_the_page_and_it_can_be_retried(
    gmail: FakeGmail, clock: FakeTime, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    gmail.errors = [_limited(429) for _ in range(5)]
    session = search(asha_client, account)
    assert session["status"] == "failed"
    assert session["page_no"] == 0
    assert session["error"] == review.RATE_LIMITED
    assert len(clock.slept) == 4
    assert stored(asha.id) == []

    retried = asha_client.post(f"/mail/sessions/{session['id']}/next").json()
    assert (retried["status"], retried["page_no"], retried["error"]) == ("ready", 1, None)
    assert "pageToken" not in gmail.lists[-1]


def test_other_gmail_errors_are_not_retried(
    gmail: FakeGmail, clock: FakeTime, asha_client: TestClient, account: uuid.UUID
) -> None:
    gmail.errors = [_limited(403, "insufficientPermissions")]
    session = search(asha_client, account)
    assert (session["status"], session["error"]) == ("failed", review.GMAIL_FAILED)
    assert clock.slept == []


def test_the_quota_budget_waits_for_the_next_minute(clean_state: None) -> None:
    fake = FakeTime()
    fake.now = 600.0 + 45  # 15 s before the next minute
    budget = QuotaBudget(get_redis(), uuid.uuid4(), limit=100, sleep=fake.sleep, clock=fake.time)
    budget.spend(COST_MESSAGE)
    assert fake.slept == []
    budget.spend(COST_MESSAGE)  # 120 > 100: waits for the next minute
    assert len(fake.slept) == 1 and 15 <= fake.slept[0] < 15.1
    budget.spend(30)  # 90 in the new minute
    assert len(fake.slept) == 1


def test_a_full_page_fits_one_minutes_budget_and_the_next_page_waits(
    gmail: FakeGmail, clock: FakeTime, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    assert clock.slept == []  # 20 + 50 x 60 + 17 x 20 units
    asha_client.post(f"/mail/sessions/{session['id']}/next")
    assert clock.slept  # the same minute's budget ran out during page 2, so it waited
    assert all(s <= 60.05 for s in clock.slept)
    assert len(page(asha_client, session["id"], 2)["messages"]) == 50


def test_a_refused_token_fails_the_page_and_asks_to_reconnect(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    gmail.refresh_error = GoogleError("refused", code="invalid_grant")
    session = search(asha_client, account)
    assert (session["status"], session["error"]) == ("failed", review.RECONNECT)
    with user_session(asha.id) as db:
        row = db.get(ConnectedAccount, account)
        assert row is not None and row.status == ConnectionStatus.NEEDS_RECONNECT
    # Searching again is refused until the account is reconnected.
    response = asha_client.post(
        "/mail/sessions",
        json={"account_id": str(account), "preset": "all_bills", "date_range": "12m"},
    )
    assert response.status_code == 409


def test_a_stale_loading_page_can_be_asked_for_again(
    gmail: FakeGmail,
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mail_router, "queue_fetch_page", lambda *args: False)
    session = search(asha_client, account)
    assert session["status"] == "loading"
    assert asha_client.post(f"/mail/sessions/{session['id']}/next").status_code == 409
    with user_session(asha.id) as db:
        db.execute(
            text("UPDATE mail_review_sessions SET updated_at = now() - interval '11 minutes'")
        )
        db.commit()
    monkeypatch.setattr(mail_router, "queue_fetch_page", tasks.queue_fetch_page)
    response = asha_client.post(f"/mail/sessions/{session['id']}/next")
    assert response.status_code == 202, response.text
    assert response.json()["page_no"] == 1


# --- Privacy: isolation, the admin, logs ---


def _make_session(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    account_id = ConnectedAccount(
        user_id=user_id,
        provider="google",
        email=f"{user_id}@gmail.com",
        encrypted_refresh_token=encrypt(REFRESH),
        scopes="",
        status="connected",
    )
    db.add(account_id)
    db.flush()
    row = MailReviewSession(
        user_id=user_id,
        connected_account_id=account_id.id,
        preset="all_bills",
        date_range="12m",
        query="invoice",
        status="ready",
    )
    db.add(row)
    db.flush()
    return row.id


def _make_message(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    session = db.get(MailReviewSession, _make_session(db, user_id))
    assert session is not None
    row = MailMessage(
        user_id=user_id,
        connected_account_id=session.connected_account_id,
        session_id=session.id,
        page_no=1,
        page_position=0,
        gmail_message_id=f"g{uuid.uuid4().hex[:12]}",
        thread_id="t1",
        body_text=SECRET_BODY,
    )
    db.add(row)
    db.flush()
    return row.id


def test_review_sessions_are_isolated(clean_state: None) -> None:
    assert_isolated("mail_review_sessions", _make_session)


def test_mail_messages_are_isolated(clean_state: None) -> None:
    assert_isolated("mail_messages", _make_message)


def test_another_user_cant_see_or_use_a_search(
    gmail: FakeGmail,
    asha: User,
    asha_client: TestClient,
    ben_client: TestClient,
    account: uuid.UUID,
) -> None:
    session = search(asha_client, account)
    assert ben_client.get(f"/mail/sessions/{session['id']}").status_code == 404
    assert ben_client.get(f"/mail/sessions/{session['id']}/pages/1").status_code == 404
    assert ben_client.post(f"/mail/sessions/{session['id']}/next").status_code == 404
    response = ben_client.post(
        "/mail/sessions",
        json={"account_id": str(account), "preset": "all_bills", "date_range": "12m"},
    )
    assert response.status_code == 404


def test_an_admin_viewing_as_the_user_is_refused(
    gmail: FakeGmail, db: Session, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)
    with signed_in("root@example.com") as admin_client:
        started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
        assert started.status_code == 200, started.text
        assert admin_client.get("/mail/presets").status_code == 403
        assert admin_client.get(f"/mail/sessions/{session['id']}").status_code == 403
        assert admin_client.get(f"/mail/sessions/{session['id']}/pages/1").status_code == 403


def test_app_admin_has_no_access(asha: User) -> None:
    with user_session(asha.id) as session:
        _make_message(session, asha.id)
        session.commit()
    for table in ("mail_review_sessions", "mail_messages"):
        with get_engine().connect() as conn, conn.begin():
            conn.execute(text(f"SET LOCAL ROLE {APP_ADMIN_ROLE}"))
            with pytest.raises(ProgrammingError, match="permission denied"):
                conn.execute(text(f"SELECT 1 FROM {table}"))  # noqa: S608 - our table names


def test_logs_carry_no_email_content(
    gmail: FakeGmail,
    asha_client: TestClient,
    account: uuid.UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG", logger="app")
    gmail.errors = [_limited(429)]
    search(asha_client, account)
    logged = caplog.text + json.dumps([r.args for r in caplog.records], default=str)
    for secret in (SECRET_BODY, "Your invoice", "shop1.ae", "Shop 1", ACCESS, REFRESH, "invoice-3"):
        assert secret not in logged


class _Failing:
    """A Gmail client whose message call raises `error`."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def get_message(self, message_id: str) -> dict[str, Any]:
        raise self.error


@pytest.mark.parametrize(
    "error",
    [
        GoogleError("Gmail gave an id that doesn't look like one"),
        GoogleError("Google answered HTTP 404: notFound", status=404),
        GoogleError("Google answered HTTP 400: invalidArgument", status=400),
        KeyError("payload"),
    ],
)
def test_one_unreadable_email_is_kept_as_a_stub(error: Exception) -> None:
    stub = review.read_message_or_stub(_Failing(error), "m007")  # type: ignore[arg-type]

    assert (stub.gmail_message_id, stub.thread_id, stub.subject) == ("m007", "m007", None)
    assert stub.snippet == review.STUB_SNIPPET


@pytest.mark.parametrize(
    "error",
    [
        GmailRateLimited("Gmail kept refusing", status=429),
        GoogleError("Google answered HTTP 401: UNAUTHENTICATED", status=401),
        GoogleError("Google answered HTTP 403: PERMISSION_DENIED", status=403),
        GoogleError("Google answered HTTP 503", status=503),
    ],
)
def test_failures_of_the_account_or_google_still_fail_the_page(error: Exception) -> None:
    with pytest.raises(type(error)):
        review.read_message_or_stub(_Failing(error), "m007")  # type: ignore[arg-type]

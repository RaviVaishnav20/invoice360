# ruff: noqa: F811 - the fixtures imported from test_mail_review are used as parameters
"""Ongoing Gmail sync (S-32.3, architecture §8.4): history paging, the expired-position fallback,
bill-like emails only, at most 50 a run, waiting for a pending quick read, the "New from Gmail"
view with its ticks and decisions, the notification, always-process senders imported with no
click, the sync status in Settings, the beat schedule and isolation.

Gmail and the AI are never called: a fake Gmail and recorded answers stand in.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db import user_session
from app.google import importing, review, sender_rules, sync, tasks
from app.google.gmail import HISTORY_URL, MESSAGES_URL, PROFILE_URL
from app.google.oauth import GoogleError
from app.models import (
    ConnectedAccount,
    LabelStatus,
    MailMessage,
    MailReviewSession,
    Notification,
    User,
)
from app.redis_client import get_redis
from app.worker import celery_app
from tests.pipeline_helpers import fake_email_label
from tests.test_mail_import import FakeRender, documents
from tests.test_mail_review import (  # noqa: F401 - fixtures used by name
    ACCESS,
    SECRET_BODY,
    FakeGmail,
    asha,
    asha_client,
    b64,
    ben,
    ben_client,
    clock,
    connect,
    gmail,
    gmail_auth,
    gmail_message,
)

NOW = dt.datetime(2026, 12, 24, 8, 0, tzinfo=dt.UTC)
LAST_SYNC = dt.datetime(2026, 12, 24, 7, 55, tzinfo=dt.UTC)
START = "1000"


class SyncGmail(FakeGmail):
    """Gmail with a mailbox history: `added` lists (history id, message id, labels) in order.

    - `history.list` answers `per_page` records a page from `startHistoryId`, and 404 when it is
      older than `oldest`;
    - `profile` gives the newest history id;
    - `messages.list` answers `bills` (the ids the "All bills" search finds), newest first.
    """

    def __init__(self, total: int = 120) -> None:
        super().__init__(total=total)
        self.added: list[tuple[int, str, list[str]]] = []
        self.bills: list[str] = []
        self.oldest = 0
        self.per_page = 2
        self.history_calls: list[dict[str, str]] = []
        self.profile_calls = 0
        self.position = int(START)

    def add(self, index: int, labels: list[str] | None = None, *, bill: bool = True) -> str:
        self.position += 1
        message_id = f"m{index:03d}"
        self.added.append((self.position, message_id, labels or ["INBOX"]))
        if bill:
            self.bills.insert(0, message_id)
        return message_id

    def get_json(self, url: str, bearer: str, max_bytes: int = 0) -> dict[str, Any]:
        assert bearer == ACCESS
        parts = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if parts.path == urlsplit(HISTORY_URL).path:
            self.urls.append(url)
            if self.errors:
                raise self.errors.pop(0)
            self.history_calls.append(query)
            start = int(query["startHistoryId"])
            if start < self.oldest:
                raise GoogleError("Google answered HTTP 404: NOT_FOUND", status=404)
            after = [a for a in self.added if a[0] > start]
            offset = int(query.get("pageToken", "0"))
            chunk = after[offset : offset + self.per_page]
            answer: dict[str, Any] = {
                "history": [
                    {"id": str(h), "messagesAdded": [{"message": {"id": m, "labelIds": labels}}]}
                    for h, m, labels in chunk
                ],
                "historyId": str(self.position),
            }
            if offset + self.per_page < len(after):
                answer["nextPageToken"] = str(offset + self.per_page)
            return answer
        if parts.path == urlsplit(PROFILE_URL).path:
            self.urls.append(url)
            self.profile_calls += 1
            return {"emailAddress": "asha.gmail@gmail.com", "historyId": str(self.position)}
        if parts.path == urlsplit(MESSAGES_URL).path:
            self.urls.append(url)
            if self.errors:
                raise self.errors.pop(0)
            self.lists.append(query)
            start = int(query.get("pageToken", "0"))
            size = int(query["maxResults"])
            listed: dict[str, Any] = {
                "messages": [{"id": m} for m in self.bills[start : start + size]],
                "resultSizeEstimate": len(self.bills),
            }
            if start + size < len(self.bills):
                listed["nextPageToken"] = str(start + size)
            return listed
        return super().get_json(url, bearer, max_bytes)


@pytest.fixture
def mailbox(gmail: FakeGmail, monkeypatch: pytest.MonkeyPatch) -> Iterator[SyncGmail]:
    fake = SyncGmail()
    monkeypatch.setattr(tasks, "make_http", lambda: fake)
    yield fake


def connect_synced(user_id: uuid.UUID, *, history_id: str | None = START) -> uuid.UUID:
    """A connected account that last synced at `LAST_SYNC`, from `history_id`."""
    account_id = connect(user_id)
    with user_session(user_id) as db:
        db.execute(
            update(ConnectedAccount)
            .where(ConnectedAccount.id == account_id)
            .values(history_id=history_id, last_sync_at=LAST_SYNC if history_id else None)
        )
        db.commit()
    return account_id


def run(user_id: uuid.UUID, account_id: uuid.UUID, now: dt.datetime = NOW) -> sync.SyncResult:
    return sync.sync_account(user_id, account_id, tasks.make_http(), get_redis(), now=now)


def account_of(user_id: uuid.UUID, account_id: uuid.UUID) -> ConnectedAccount:
    with user_session(user_id) as db:
        row = db.get(ConnectedAccount, account_id)
        assert row is not None
        db.expunge(row)
        return row


def synced(user_id: uuid.UUID) -> list[MailMessage]:
    with user_session(user_id) as db:
        rows = list(
            db.scalars(
                select(MailMessage)
                .join(MailReviewSession, MailReviewSession.id == MailMessage.session_id)
                .where(MailReviewSession.kind == "sync")
                .order_by(MailMessage.page_no, MailMessage.page_position)
            )
        )
        for row in rows:
            db.expunge(row)
        return rows


def notifications_of(user_id: uuid.UUID) -> list[Notification]:
    """The user's notifications about new emails from sync."""
    with user_session(user_id) as db:
        rows = list(
            db.scalars(
                select(Notification).where(
                    Notification.user_id == user_id, Notification.type == "gmail_new"
                )
            )
        )
        for row in rows:
            db.expunge(row)
        return rows


def finish_labels(user_id: uuid.UUID) -> None:
    """The pending quick read of the sync page is done (as `google.label_page` would leave it)."""
    with user_session(user_id) as db:
        db.execute(
            update(MailReviewSession)
            .where(MailReviewSession.kind == "sync")
            .values(label_status=LabelStatus.DONE)
        )
        db.commit()


def label(item: int, kind: str, **fields: Any) -> dict[str, Any]:
    return {
        "item": item,
        "kind": kind,
        "merchant": fields.get("merchant", "Shop"),
        "amount": fields.get("amount"),
        "currency": fields.get("currency"),
        "key_detail": None,
        "reference": None,
        "bank": None,
        "last4": None,
        "reason": "test",
        "confidence": "high",
    }


# --- Position and history ---


def test_the_first_sync_saves_the_position_and_reads_nothing(
    mailbox: SyncGmail, asha: User
) -> None:
    mailbox.position = 4321
    account = connect_synced(asha.id, history_id=None)

    result = run(asha.id, account)

    assert result.page is None and result.caught_up
    row = account_of(asha.id, account)
    assert (row.history_id, row.last_sync_at, row.sync_status) == ("4321", NOW, "ok")
    assert mailbox.history_calls == [] and mailbox.lists == []
    assert synced(asha.id) == []


def test_history_is_read_page_by_page_and_only_new_bills_are_saved(
    mailbox: SyncGmail, asha: User
) -> None:
    account = connect_synced(asha.id)
    first = mailbox.add(3)
    mailbox.add(4, bill=False)  # a new email that isn't a bill
    mailbox.add(5, ["SENT"])  # the user's own sent mail
    mailbox.add(6, ["DRAFT"])
    forwarded = mailbox.add(9, ["SENT", "INBOX"])  # a bill the user forwarded to themselves
    second = mailbox.add(7)
    third = mailbox.add(8)

    result = run(asha.id, account)

    # Seven records, two a page: four pages, each from the next page token.
    assert [c.get("pageToken") for c in mailbox.history_calls] == [None, "2", "4", "6"]
    assert {c["startHistoryId"] for c in mailbox.history_calls} == {START}
    assert all(c["historyTypes"] == "messageAdded" for c in mailbox.history_calls)
    # The bills search reaches back a day before the last sync.
    since = int((LAST_SYNC - sync.MARGIN).timestamp())
    assert mailbox.lists[0]["q"].endswith(f"after:{since}")
    rows = synced(asha.id)
    assert [r.gmail_message_id for r in rows] == [first, forwarded, second, third]  # oldest first
    assert {r.page_no for r in rows} == {1}
    # Only the bills were read in full.
    read = {urlsplit(u).path.rsplit("/", 1)[1] for u in mailbox.urls if "format=full" in u}
    assert read == {first, forwarded, second, third}
    assert result.page == 1 and result.saved == 4 and result.caught_up
    row = account_of(asha.id, account)
    assert (row.history_id, row.last_sync_at, row.sync_status, row.sync_error) == (
        str(mailbox.position),
        NOW,
        "ok",
        None,
    )


def test_nothing_new_only_moves_the_position(mailbox: SyncGmail, asha: User) -> None:
    account = connect_synced(asha.id)
    mailbox.position = 1500  # other mailbox changes, no new messages

    result = run(asha.id, account)

    assert result.page is None and mailbox.lists == []
    assert account_of(asha.id, account).history_id == "1500"


def test_an_expired_position_falls_back_to_a_date_search(mailbox: SyncGmail, asha: User) -> None:
    account = connect_synced(asha.id)
    known = mailbox.add(1)
    fresh = mailbox.add(2)
    mailbox.oldest = 1500  # Gmail no longer has history from 1000
    with user_session(asha.id) as db:  # the first was already listed by a search
        db.add(
            MailMessage(
                user_id=asha.id,
                connected_account_id=account,
                gmail_message_id=known,
                thread_id="t001",
            )
        )
        db.commit()

    result = run(asha.id, account)

    since = int((LAST_SYNC - sync.MARGIN).timestamp())
    assert len(mailbox.history_calls) == 1 and mailbox.profile_calls == 1
    assert mailbox.lists[0]["q"].endswith(f"after:{since}")
    assert [r.gmail_message_id for r in synced(asha.id)] == [fresh]
    assert result.caught_up
    # Sync goes on from the position read before the search.
    assert account_of(asha.id, account).history_id == str(mailbox.position)


def test_running_again_never_duplicates(mailbox: SyncGmail, asha: User) -> None:
    account = connect_synced(asha.id)
    mailbox.add(1)
    run(asha.id, account)
    finish_labels(asha.id)
    with user_session(asha.id) as db:  # as if the position hadn't been saved
        db.execute(update(ConnectedAccount).values(history_id=START))
        db.commit()

    result = run(asha.id, account)

    assert result.page is None
    assert len(synced(asha.id)) == 1


def test_more_than_fifty_new_bills_take_several_runs(mailbox: SyncGmail, asha: User) -> None:
    account = connect_synced(asha.id)
    mailbox.per_page = 500
    ids = [mailbox.add(i) for i in range(60)]

    first = run(asha.id, account)

    assert first.saved == 50 and not first.caught_up
    assert account_of(asha.id, account).history_id == START  # read from here again next time
    finish_labels(asha.id)

    second = run(asha.id, account)

    assert second.saved == 10 and second.caught_up and second.page == 2
    assert [r.gmail_message_id for r in synced(asha.id)] == ids
    assert account_of(asha.id, account).history_id == str(mailbox.position)


def test_a_pending_quick_read_is_waited_for_unless_stale(mailbox: SyncGmail, asha: User) -> None:
    account = connect_synced(asha.id)
    mailbox.add(1)
    run(asha.id, account)  # page 1, its quick read pending
    mailbox.add(2)

    waiting = run(asha.id, account, NOW + dt.timedelta(minutes=5))

    assert waiting.skipped == "labelling" and len(synced(asha.id)) == 1

    # Much later the quick read is taken as lost: page 1 stays without labels, page 2 is saved.
    later = run(asha.id, account, NOW + dt.timedelta(hours=1))

    assert later.page == 2
    with user_session(asha.id) as db:
        session = db.scalars(select(MailReviewSession)).one()
        assert session.failed_label_pages == [1]


def test_runs_never_overlap(mailbox: SyncGmail, asha: User) -> None:
    account = connect_synced(asha.id)
    get_redis().set(f"gmail:sync:{account}", "another-run", ex=60)
    try:
        assert run(asha.id, account).skipped == "locked"
    finally:
        get_redis().delete(f"gmail:sync:{account}")
    assert mailbox.history_calls == []


# --- Failures and the status in Settings ---


def test_a_gmail_failure_is_shown_in_settings_and_the_next_run_retries(
    mailbox: SyncGmail, asha: User, asha_client: TestClient
) -> None:
    account = connect_synced(asha.id)
    mailbox.add(1)
    mailbox.errors.append(GoogleError("Google answered HTTP 400: failedPrecondition", status=400))

    result = run(asha.id, account)

    assert result.skipped == "failed"
    [item] = asha_client.get("/connected-accounts").json()
    assert item["sync_status"] == "failed"
    assert item["sync_error"] == sync.GMAIL_FAILED
    assert account_of(asha.id, account).history_id == START  # nothing skipped

    run(asha.id, account)

    [item] = asha_client.get("/connected-accounts").json()
    assert (item["sync_status"], item["sync_error"]) == ("ok", None)
    assert item["last_sync_at"] is not None
    assert len(synced(asha.id)) == 1


def test_a_refused_token_asks_to_reconnect_and_later_runs_skip_it(
    mailbox: SyncGmail, asha: User
) -> None:
    account = connect_synced(asha.id)
    mailbox.refresh_error = GoogleError(
        "Google answered HTTP 400: invalid_grant", code="invalid_grant"
    )

    assert run(asha.id, account).skipped == "failed"
    row = account_of(asha.id, account)
    assert (row.status, row.sync_status) == ("needs_reconnect", "failed")
    assert run(asha.id, account).skipped == "gone"
    assert sync.accounts_to_sync() == []


def test_the_beat_queues_every_connected_account(
    mailbox: SyncGmail, asha: User, ben: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = connect_synced(asha.id)
    second = connect(ben.id, "ben.gmail@gmail.com")
    broken = connect(ben.id, "ben.old@gmail.com")
    with user_session(ben.id) as db:
        db.execute(
            update(ConnectedAccount)
            .where(ConnectedAccount.id == broken)
            .values(status="needs_reconnect")
        )
        db.commit()
    queued: list[tuple[Any, str]] = []
    monkeypatch.setattr(
        tasks.sync_account_task,
        "apply_async",
        lambda args, queue: queued.append((tuple(args), queue)),
    )

    tasks.sync_all_task()

    assert sorted(queued) == sorted(
        [((str(asha.id), str(first)), "pipeline"), ((str(ben.id), str(second)), "pipeline")]
    )
    entry = celery_app.conf.beat_schedule["sync-gmail"]
    assert entry["task"] == tasks.SYNC_TASK and entry["options"] == {"queue": "maintenance"}
    assert str(entry["schedule"]._orig_minute) == "*/5"


# --- Labelled, listed under "New", notified ---


def test_new_bills_are_labelled_listed_and_notified(
    mailbox: SyncGmail, asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = connect_synced(asha.id)
    mailbox.add(1)
    mailbox.add(2)
    fake_email_label(
        monkeypatch,
        {
            "items": [
                label(1, "invoice", amount="120.00", currency="AED"),
                label(2, "promotion"),
            ]
        },
    )

    tasks.sync_account_task(str(asha.id), str(account))  # the quick read runs inline

    new = asha_client.get("/mail/sync/new")
    assert new.status_code == 200, new.text
    body = new.json()
    assert body["label_pending"] is False
    by_id = {m["gmail_message_id"]: m for m in body["messages"]}
    assert by_id["m001"]["label"]["kind"] == "invoice" and by_id["m001"]["ticked"] is True
    assert by_id["m002"]["label"]["kind"] == "promotion" and by_id["m002"]["ticked"] is False
    [note] = notifications_of(asha.id)
    assert (note.title, note.link, note.type) == (
        "1 new bill in Gmail",
        "/email?view=new",
        "gmail_new",
    )
    assert SECRET_BODY not in (note.body or "")
    # The review screen's newest search isn't the sync session.
    assert asha_client.get("/mail/sessions/latest").status_code == 404


def test_new_emails_can_be_ticked_processed_and_skipped(
    mailbox: SyncGmail, asha: User, asha_client: TestClient, ben_client: TestClient
) -> None:
    account = connect_synced(asha.id)
    mailbox.add(1)
    mailbox.add(2)
    tasks.sync_account_task(str(asha.id), str(account))
    ids = {
        m["gmail_message_id"]: m["id"] for m in asha_client.get("/mail/sync/new").json()["messages"]
    }

    ticked = asha_client.put("/mail/sync/ticks", json={"ticked": [ids["m001"]]})
    assert ticked.status_code == 200 and ticked.json()["changed"] == [ids["m001"]]
    done = asha_client.post(
        "/mail/sync/decisions", json={"action": "process", "ids": [ids["m001"]]}
    )
    assert done.status_code == 200, done.text
    skipped = asha_client.post(
        "/mail/sync/decisions", json={"action": "skip", "ids": [ids["m002"]]}
    )
    assert skipped.status_code == 200

    rows = {r.gmail_message_id: r for r in synced(asha.id)}
    assert (rows["m001"].decision, rows["m001"].import_status) == ("processed", "queued")
    assert rows["m002"].decision == "skipped"
    # Decided emails stay listed for a while, with their decision.
    listed = {
        m["gmail_message_id"]: m["decision"]
        for m in asha_client.get("/mail/sync/new").json()["messages"]
    }
    assert listed == {"m001": "processed", "m002": "skipped"}
    # Another user sees none of it and can't change it.
    assert ben_client.get("/mail/sync/new").json()["messages"] == []
    refused = ben_client.post(
        "/mail/sync/decisions", json={"action": "unskip", "ids": [ids["m002"]]}
    )
    assert refused.status_code == 404
    assert ben_client.put("/mail/sync/ticks", json={"ticked": [ids["m002"]]}).status_code == 404


def test_the_new_view_is_empty_before_any_sync(
    mailbox: SyncGmail, asha: User, asha_client: TestClient
) -> None:
    connect_synced(asha.id)
    assert asha_client.get("/mail/sync/new").json() == {"messages": [], "label_pending": False}


def test_an_always_process_senders_new_email_is_imported_with_no_click(
    mailbox: SyncGmail,
    asha: User,
    asha_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    db: Session,
) -> None:
    monkeypatch.setattr(tasks, "IMPORT_PROCESSED", True)
    monkeypatch.setattr(importing, "render_email", FakeRender())
    account = connect_synced(asha.id)
    response = asha_client.put(
        "/mail/sender-rules", json={"sender": "billing@shop3.ae", "rule": "always_process"}
    )
    assert response.status_code == 200
    mailbox.add(3)  # Shop 3, with a PDF invoice attached
    mailbox.add(4)  # Shop 4: no rule, left for review
    fake_email_label(
        monkeypatch,
        {"items": [label(1, "invoice", amount="30.00", currency="AED"), label(2, "invoice")]},
    )

    tasks.sync_account_task(str(asha.id), str(account))

    rows = {r.gmail_message_id: r for r in synced(asha.id)}
    assert (rows["m003"].decision, rows["m003"].decided_by, rows["m003"].import_status) == (
        "processed",
        "sender_rule",
        "done",
    )
    assert rows["m004"].decision is None and rows["m004"].ticked
    assert [d.mail_message_id for d in documents(asha.id)] == [rows["m003"].id]
    [note] = notifications_of(asha.id)
    assert note.title == "1 new bill in Gmail"
    assert note.body == (
        "Review them on the Email tab. 1 from senders you always process is being imported."
    )


GMAIL_FAIL = gmail_auth("billing@shop3.ae", dmarc="fail")
FORGED_PASS = gmail_auth("billing@shop3.ae")  # written by the sender, below Gmail's own


@pytest.mark.parametrize(
    "auth",
    [
        pytest.param([], id="no-result"),
        pytest.param([GMAIL_FAIL], id="dmarc-fail"),
        pytest.param([GMAIL_FAIL, FORGED_PASS], id="forged-pass-below-gmails"),
        pytest.param(
            [{**FORGED_PASS, "value": FORGED_PASS["value"].replace("mx.google.com", "mx.evil")}],
            id="not-gmails",
        ),
    ],
)
def test_a_faked_always_process_email_waits_for_review(
    mailbox: SyncGmail,
    asha: User,
    asha_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    auth: list[dict[str, str]],
) -> None:
    """S-36.7: anyone can write an always-process sender's address. Without DMARC pass in Gmail's
    own header the email is neither processed nor ticked: it waits in the new emails for review."""
    monkeypatch.setattr(tasks, "IMPORT_PROCESSED", True)
    monkeypatch.setattr(importing, "render_email", FakeRender())
    account = connect_synced(asha.id)
    response = asha_client.put(
        "/mail/sender-rules", json={"sender": "billing@shop3.ae", "rule": "always_process"}
    )
    assert response.status_code == 200
    headers = mailbox.messages[3]["payload"]["headers"]
    headers[:] = [h for h in headers if h["name"] != "Authentication-Results"] + auth
    mailbox.add(3)
    fake_email_label(monkeypatch, {"items": [label(1, "promotion")]})

    tasks.sync_account_task(str(asha.id), str(account))

    [row] = synced(asha.id)
    assert (row.decision, row.decided_by, row.ticked, row.sender_verified) == (
        None,
        None,
        False,
        False,
    )
    assert documents(asha.id) == []
    listed = asha_client.get("/mail/sync/new").json()["messages"]
    assert [(m["gmail_message_id"], m["decision"]) for m in listed] == [("m003", None)]


def test_a_failed_quick_read_still_lists_and_notifies(
    mailbox: SyncGmail, asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.llm.base import LLMError

    account = connect_synced(asha.id)
    mailbox.add(1)
    mailbox.add(2)
    fake_email_label(monkeypatch, LLMError("down"))

    tasks.sync_account_task(str(asha.id), str(account))

    assert len(asha_client.get("/mail/sync/new").json()["messages"]) == 2
    [note] = notifications_of(asha.id)
    assert note.title == "2 new bills in Gmail"


def test_new_emails_message() -> None:
    from app.google.label import new_emails_message

    assert new_emails_message(0, 0) is None
    assert new_emails_message(3, 0) == ("3 new bills in Gmail", "Review them on the Email tab.")
    assert new_emails_message(0, 2) == (
        "Importing 2 bills from Gmail",
        "2 from senders you always process are being imported.",
    )


def test_the_sync_command_runs_a_sync_of_every_account_now(
    mailbox: SyncGmail, asha: User, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.google import __main__ as google_cli

    account = connect_synced(asha.id)
    mailbox.add(1)

    assert google_cli.main(["sync"]) == 0  # tasks run inline in tests

    assert "Queued a Gmail sync of 1 account(s)." in capsys.readouterr().out
    assert [r.gmail_message_id for r in synced(asha.id)] == ["m001"]
    assert account_of(asha.id, account).sync_status == "ok"


# --- One odd email never stops the sync (S-36.2) ---


def test_an_email_with_a_nul_is_saved_without_it(mailbox: SyncGmail, asha: User) -> None:
    account = connect_synced(asha.id)
    message_id = mailbox.add(1)
    odd = mailbox.messages[1]
    odd["snippet"] = "Total\x00 due"
    odd["payload"]["headers"] = [
        {"name": "From", "value": "Shop\x00 1 <billing@shop1.ae>"},
        {"name": "Subject", "value": "Your\x00 invoice"},
    ]
    odd["payload"]["parts"][0]["body"]["data"] = b64(b"Total AED\x00 42")

    result = run(asha.id, account)

    assert result.saved == 1 and result.skipped is None
    [row] = synced(asha.id)
    assert row.gmail_message_id == message_id
    assert (row.subject, row.from_name, row.snippet) == ("Your invoice", "Shop 1", "Total due")
    assert row.body_text == "Total AED 42"
    saved = account_of(asha.id, account)
    assert (saved.history_id, saved.sync_status) == (str(mailbox.position), "ok")


def test_an_email_that_cant_be_saved_is_a_stub_and_the_position_moves(
    mailbox: SyncGmail, asha: User
) -> None:
    account = connect_synced(asha.id)
    unsaveable = mailbox.add(1)
    unreadable = mailbox.add(2)
    fine = mailbox.add(4)
    # Postgres can't store a lone surrogate; Gmail's JSON can carry one.
    mailbox.messages[1]["payload"]["headers"][1]["value"] = "Your invoice \ud800"
    mailbox.messages[2]["id"] = "not an id!"  # Gmail answered something broken for this one

    result = run(asha.id, account)

    assert result.saved == 3 and result.skipped is None
    rows = {r.gmail_message_id: r for r in synced(asha.id)}
    assert set(rows) == {unsaveable, unreadable, fine}
    for stub in (rows[unsaveable], rows[unreadable]):
        assert (stub.subject, stub.from_email, stub.body_text) == (None, None, None)
        assert stub.snippet == review.STUB_SNIPPET
    assert rows[fine].subject == "Your invoice 4"
    saved = account_of(asha.id, account)
    assert (saved.history_id, saved.sync_status, saved.sync_error) == (
        str(mailbox.position),
        "ok",
        None,
    )

    finish_labels(asha.id)
    later = mailbox.add(5)
    run(asha.id, account)

    assert later in {r.gmail_message_id for r in synced(asha.id)}  # the stubs held nothing back


def test_a_failed_save_says_so_and_the_next_run_saves(
    mailbox: SyncGmail, asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = connect_synced(asha.id)
    mailbox.add(1)

    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("database went away")

    with monkeypatch.context() as patch:
        patch.setattr(sender_rules, "apply_to_page", broken)
        result = run(asha.id, account)

    assert result.skipped == "failed"
    [item] = asha_client.get("/connected-accounts").json()
    assert (item["sync_status"], item["sync_error"]) == ("failed", sync.FAILED)
    assert account_of(asha.id, account).history_id == START
    assert synced(asha.id) == []  # the page was rolled back as a whole

    result = run(asha.id, account)

    assert result.saved == 1
    [item] = asha_client.get("/connected-accounts").json()
    assert (item["sync_status"], item["sync_error"]) == ("ok", None)
    assert [r.gmail_message_id for r in synced(asha.id)] == ["m001"]

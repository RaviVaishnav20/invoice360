# ruff: noqa: F811 - the fixtures imported from test_mail_review are used as parameters
"""Turning processed Gmail emails into documents (S-32.1, architecture §8.4).

Gmail is never called: `ImportGmail` answers with seven emails of every shape. Chromium isn't
started here either: `fake_render` stands in for `app.google.render` (its own tests drive the
real browser, `test_mail_render.py`).
"""

import datetime as dt
import io
import uuid
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents import service
from app.google import importing, review, tasks
from app.google.gmail import MESSAGES_URL
from app.google.oauth import GoogleError
from app.google.render import EmailContent
from app.models import (
    MAIL_BODY_PART,
    Batch,
    ConnectedAccount,
    Document,
    Invoice,
    MailMessage,
    User,
    UserRole,
)
from app.pipeline.tasks import start_pipeline
from app.redis_client import get_redis
from app.storage import get_storage
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import skip_quality_gate
from tests.test_mail_review import (  # noqa: F401 - fixtures used by name
    SECRET_BODY,
    FakeGmail,
    account,
    asha,
    asha_client,
    b64,
    ben,
    ben_client,
    clock,
    gmail,
    search,
)

SENT = dt.datetime(2026, 11, 12, 9, 30, tzinfo=dt.UTC)


def pdf_with(text_: str) -> bytes:
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), text_)
        return bytes(doc.tobytes())


def image_bytes(fmt: str, colour: str) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (40, 30), colour).save(out, fmt)
    return out.getvalue()


INVOICE_A = pdf_with("Tax invoice A")
INVOICE_B = pdf_with("Tax invoice B")
INVOICE_C = pdf_with("Tax invoice C")
RECEIPT_JPG = image_bytes("JPEG", "red")
RECEIPT_PNG = image_bytes("PNG", "blue")
LOGO_PNG = image_bytes("PNG", "green")
CALENDAR = b"BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n"


def _attachment(att_id: str, filename: str, mime: str, data: bytes) -> dict[str, Any]:
    return {
        "mimeType": mime,
        "filename": filename,
        "body": {"attachmentId": att_id, "size": len(data)},
    }


def _html(markup: str) -> dict[str, Any]:
    return {"mimeType": "text/html", "body": {"data": b64(markup.encode())}}


def _plain(body: str) -> dict[str, Any]:
    return {"mimeType": "text/plain", "body": {"data": b64(body.encode())}}


def _message(index: int, parts: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": f"m{index:03d}",
        "threadId": f"t{index:03d}",
        "snippet": "Your order is confirmed",
        "internalDate": str(int(SENT.timestamp() * 1000)),
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [
                {"name": "From", "value": f"Shop {index} <billing@shop{index}.ae>"},
                {"name": "Subject", "value": f"Your invoice {index}"},
            ],
            "parts": parts,
        },
    }


class ImportGmail(FakeGmail):
    """Seven emails: two PDF invoices, an image receipt, one with a PDF and an image, a calendar
    invite only, an HTML email with its own logo, and a plain-text email."""

    def __init__(self) -> None:
        super().__init__(total=0)
        self.attachments = {
            "a0": INVOICE_A,
            "a1": INVOICE_B,
            "a2": RECEIPT_JPG,
            "a3pdf": INVOICE_C,
            "a3png": RECEIPT_PNG,
            "a4": CALENDAR,
            "logo": LOGO_PNG,
        }
        logo = {
            "mimeType": "image/png",
            "filename": "logo.png",
            "headers": [
                {"name": "Content-ID", "value": "<logo@shop>"},
                {"name": "Content-Disposition", "value": 'inline; filename="logo.png"'},
            ],
            "body": {"attachmentId": "logo", "size": len(LOGO_PNG)},
        }
        self.messages = [
            _message(
                0,
                [
                    _html("<p>Invoice attached</p>"),
                    _attachment("a0", "inv-a.pdf", "application/pdf", INVOICE_A),
                ],
            ),
            _message(
                1,
                [
                    _plain("See attached"),
                    _attachment("a1", "inv-b.pdf", "application/octet-stream", INVOICE_B),
                ],
            ),
            _message(
                2, [_plain("Receipt"), _attachment("a2", "receipt.jpg", "image/jpeg", RECEIPT_JPG)]
            ),
            _message(
                3,
                [
                    _plain("Two files"),
                    _attachment("a3pdf", "inv-c.pdf", "application/pdf", INVOICE_C),
                    _attachment("a3png", "card.png", "image/png", RECEIPT_PNG),
                ],
            ),
            _message(
                4,
                [
                    _html("<p>Flight DXB-BOM AED 1,250</p>"),
                    _attachment("a4", "invite.ics", "text/calendar", CALENDAR),
                ],
            ),
            _message(
                5,
                [
                    _html(
                        '<img src="cid:logo@shop"><img src="https://track.example/p.gif">'
                        "<p>Order 42</p>"
                    ),
                    logo,
                ],
            ),
            _message(6, [_plain(f"Thanks for your order.\n{SECRET_BODY}")]),
        ]

    def get_json(self, url: str, bearer: str, max_bytes: int = 0) -> dict[str, Any]:
        path = urlsplit(url).path.removeprefix(urlsplit(MESSAGES_URL).path)
        if "/attachments/" not in path:
            return super().get_json(url, bearer, max_bytes)
        self.urls.append(url)
        if self.errors:
            raise self.errors.pop(0)
        data = self.attachments[path.rsplit("/", 1)[1]]
        return {"size": len(data), "data": b64(data)}


class FakeRender:
    def __init__(self) -> None:
        self.calls: list[EmailContent] = []

    def __call__(self, content: EmailContent) -> bytes:
        self.calls.append(content)
        return pdf_with(f"Rendered email {len(self.calls)} {content.subject}")


@pytest.fixture
def importer(
    gmail: FakeGmail, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[ImportGmail, FakeRender, list[uuid.UUID]]]:
    fake = ImportGmail()
    monkeypatch.setattr(tasks, "make_http", lambda: fake)
    monkeypatch.setattr(tasks, "IMPORT_PROCESSED", True)
    render = FakeRender()
    monkeypatch.setattr(importing, "render_email", render)
    started: list[uuid.UUID] = []
    monkeypatch.setattr(service, "start_pipeline", lambda _user, doc: started.append(doc))
    yield fake, render, started


def page_rows(user_id: uuid.UUID, session_id: str) -> list[MailMessage]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(MailMessage)
                .where(MailMessage.session_id == uuid.UUID(session_id))
                .order_by(MailMessage.page_position)
            )
        )


def documents(user_id: uuid.UUID) -> list[Document]:
    with user_session(user_id) as db:
        rows = list(db.scalars(select(Document).order_by(Document.seq)))
        for row in rows:
            db.expunge(row)
        return rows


def process(client: TestClient, session_id: str, ids: list[uuid.UUID]) -> None:
    response = client.post(
        f"/mail/sessions/{session_id}/decisions",
        json={"action": "process", "ids": [str(i) for i in ids]},
    )
    assert response.status_code == 200, response.text


def by_gmail(rows: list[MailMessage]) -> dict[str, MailMessage]:
    return {row.gmail_message_id: row for row in rows}


# --- Seven emails ---


def test_processing_seven_emails_creates_the_right_documents(
    importer: tuple[ImportGmail, FakeRender, list[uuid.UUID]],
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
) -> None:
    _, render, started = importer
    session = search(asha_client, account)
    rows = page_rows(asha.id, session["id"])
    assert len(rows) == 7
    process(asha_client, session["id"], [r.id for r in rows])

    docs = documents(asha.id)
    ids = {r.gmail_message_id: r.id for r in rows}
    made = sorted((d.mail_message_id, d.mail_part, d.original_filename, d.mime) for d in docs)
    pdf, jpg, png = "application/pdf", "image/jpeg", "image/png"
    assert made == sorted(
        [
            (ids["m000"], 0, "inv-a.pdf", pdf),
            (ids["m001"], 0, "inv-b.pdf", pdf),
            (ids["m002"], 0, "receipt.jpg", jpg),
            (ids["m003"], 0, "inv-c.pdf", pdf),
            (ids["m003"], 1, "card.png", png),
            (ids["m004"], MAIL_BODY_PART, "email.pdf", pdf),  # a calendar invite isn't a bill
            (ids["m005"], MAIL_BODY_PART, "email.pdf", pdf),  # its logo isn't an attachment
            (ids["m006"], MAIL_BODY_PART, "email.pdf", pdf),
        ]
    )
    assert {d.source_channel for d in docs} == {"gmail"}
    assert {d.connected_account_id for d in docs} == {account}
    assert {d.status for d in docs} == {"queued"}
    assert sorted(started) == sorted(d.id for d in docs)

    # One batch for the review page.
    assert len({d.batch_id for d in docs}) == 1
    with user_session(asha.id) as db:
        batch = db.get(Batch, docs[0].batch_id)
        assert batch is not None
        assert (batch.source_channel, batch.mail_session_id, batch.mail_page) == (
            "gmail",
            uuid.UUID(session["id"]),
            1,
        )

    first = next(d for d in docs if d.original_filename == "inv-a.pdf")
    assert first.source_email == {
        "from_name": "Shop 0",
        "from_email": "billing@shop0.ae",
        "subject": "Your invoice 0",
        "sent_at": SENT.isoformat(),
    }
    with get_storage().open(first.original_key or "") as stream:
        assert stream.read() == INVOICE_A

    # What went to the renderer: the HTML, the email's own logo, and the plain text.
    rendered = {c.subject: c for c in render.calls}
    assert set(rendered) == {"Your invoice 4", "Your invoice 5", "Your invoice 6"}
    assert rendered["Your invoice 5"].images == {"logo@shop": LOGO_PNG}
    assert rendered["Your invoice 5"].html and "cid:logo@shop" in rendered["Your invoice 5"].html
    assert rendered["Your invoice 6"].html is None
    assert SECRET_BODY in (rendered["Your invoice 6"].plain or "")
    assert rendered["Your invoice 4"].sent_at == SENT

    after = by_gmail(page_rows(asha.id, session["id"]))
    assert {r.import_status for r in after.values()} == {"done"}
    assert all(r.imported_at is not None and r.import_error is None for r in after.values())


def test_processing_again_does_nothing(
    importer: tuple[ImportGmail, FakeRender, list[uuid.UUID]],
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
) -> None:
    fake, render, started = importer
    session = search(asha_client, account)
    rows = page_rows(asha.id, session["id"])
    process(asha_client, session["id"], [r.id for r in rows])
    before = sorted(d.id for d in documents(asha.id))
    queued = len(started)

    # The same task delivered again, and the import run again by hand.
    tasks.import_messages_task(str(asha.id), [str(r.id) for r in rows])
    for row in rows:
        assert importing.import_message(asha.id, row.id, fake, get_redis(), get_storage()) == 0
    # Asking to process again is refused: they're decided.
    again = asha_client.post(
        f"/mail/sessions/{session['id']}/decisions",
        json={"action": "process", "ids": [str(rows[0].id)]},
    )
    assert again.status_code == 409
    # A new search lists them again, still processed and imported.
    second = search(asha_client, account)

    assert sorted(d.id for d in documents(asha.id)) == before
    assert len(started) == queued and len(render.calls) == 3
    relisted = page_rows(asha.id, second["id"])
    assert len(relisted) == 7
    assert {(r.decision, r.import_status) for r in relisted} == {("processed", "done")}


def test_a_second_delivery_racing_the_first_adds_nothing(
    importer: tuple[ImportGmail, FakeRender, list[uuid.UUID]],
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both deliveries read Gmail before either stores: the second finds the email imported."""
    fake, _, _ = importer
    monkeypatch.setattr(tasks, "IMPORT_PROCESSED", False)
    session = search(asha_client, account)
    row = by_gmail(page_rows(asha.id, session["id"]))["m003"]
    process(asha_client, session["id"], [row.id])

    real = importing._read_parts
    inner: list[int] = []

    def read_then_race(work: Any, http: Any, redis_client: Any) -> Any:
        parts = real(work, http, redis_client)
        if not inner:
            inner.append(-1)  # the second delivery runs once, with the real read
            monkeypatch.setattr(importing, "_read_parts", real)
            inner[0] = importing.import_message(asha.id, row.id, fake, get_redis(), get_storage())
        return parts

    monkeypatch.setattr(importing, "_read_parts", read_then_race)
    assert importing.import_message(asha.id, row.id, fake, get_redis(), get_storage()) == 0
    assert inner == [2]
    assert len(documents(asha.id)) == 2


def test_the_same_file_uploaded_before_is_a_duplicate(
    importer: tuple[ImportGmail, FakeRender, list[uuid.UUID]],
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
) -> None:
    with user_session(asha.id) as db:
        out = service.upload_documents(
            db, get_storage(), asha.id, [service.IncomingFile("a.pdf", io.BytesIO(INVOICE_A))]
        )
    uploaded = out.results[0].document_id
    session = search(asha_client, account)
    row = by_gmail(page_rows(asha.id, session["id"]))["m000"]
    process(asha_client, session["id"], [row.id])
    imported = next(d for d in documents(asha.id) if d.mail_message_id == row.id)
    assert (imported.status, imported.duplicate_of) == ("duplicate", uploaded)


# --- Failures ---


def test_gmail_failing_marks_the_email_failed_and_stores_nothing(
    importer: tuple[ImportGmail, FakeRender, list[uuid.UUID]],
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake, _, _ = importer
    session = search(asha_client, account)
    rows = by_gmail(page_rows(asha.id, session["id"]))
    fake.errors = [GoogleError("gone", status=404)]
    process(asha_client, session["id"], [rows["m003"].id])
    failed = by_gmail(page_rows(asha.id, session["id"]))["m003"]
    assert (failed.decision, failed.import_status, failed.import_error) == (
        "processed",
        "failed",
        importing.GONE,
    )
    assert documents(asha.id) == []

    # The second attachment fails after the first was read: still nothing half-stored.
    monkeypatch.setattr(tasks, "IMPORT_PROCESSED", False)
    fake.errors = []
    real = fake.get_json
    seen: list[str] = []

    def fail_second(url: str, bearer: str, max_bytes: int = 0) -> dict[str, Any]:
        if "/attachments/" in url:
            seen.append(url)
            if len(seen) == 2:
                raise GoogleError("server error", status=400)
        return real(url, bearer, max_bytes)

    monkeypatch.setattr(fake, "get_json", fail_second)
    assert importing.import_message(asha.id, failed.id, fake, get_redis(), get_storage()) == 0
    assert by_gmail(page_rows(asha.id, session["id"]))["m003"].import_error == review.GMAIL_FAILED
    assert documents(asha.id) == []


def test_an_account_that_needs_reconnecting_fails_the_import(
    importer: tuple[ImportGmail, FakeRender, list[uuid.UUID]],
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
) -> None:
    session = search(asha_client, account)
    row = by_gmail(page_rows(asha.id, session["id"]))["m000"]
    with user_session(asha.id) as db:
        db.execute(
            text("UPDATE connected_accounts SET status = 'needs_reconnect' WHERE id = :a"),
            {"a": account},
        )
        db.commit()
    process(asha_client, session["id"], [row.id])
    after = by_gmail(page_rows(asha.id, session["id"]))["m000"]
    assert (after.import_status, after.import_error) == ("failed", review.RECONNECT)
    assert documents(asha.id) == []


def test_a_failed_queue_marks_the_emails_failed(
    importer: tuple[ImportGmail, FakeRender, list[uuid.UUID]],
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = search(asha_client, account)
    row = by_gmail(page_rows(asha.id, session["id"]))["m000"]

    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise ConnectionError("broker down")

    monkeypatch.setattr(tasks.import_messages_task, "apply_async", broken)
    process(asha_client, session["id"], [row.id])
    after = by_gmail(page_rows(asha.id, session["id"]))["m000"]
    assert (after.decision, after.import_status, after.import_error) == (
        "processed",
        "failed",
        importing.QUEUE_FAILED,
    )


def test_skipping_imports_nothing(
    importer: tuple[ImportGmail, FakeRender, list[uuid.UUID]],
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
) -> None:
    fake, _, _ = importer
    session = search(asha_client, account)
    rows = page_rows(asha.id, session["id"])
    response = asha_client.post(
        f"/mail/sessions/{session['id']}/decisions",
        json={"action": "skip", "ids": [str(r.id) for r in rows]},
    )
    assert response.status_code == 200
    assert importing.import_message(asha.id, rows[0].id, fake, get_redis(), get_storage()) == 0
    assert documents(asha.id) == []
    assert {r.import_status for r in page_rows(asha.id, session["id"])} == {None}


# --- The invoice detail, isolation, the admin and disconnecting ---


@pytest.fixture
def imported_invoice(
    importer: tuple[ImportGmail, FakeRender, list[uuid.UUID]],
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> uuid.UUID:
    """m000's PDF, run through the (stubbed) pipeline into an invoice."""
    monkeypatch.setattr(service, "start_pipeline", start_pipeline)  # the real one, eager
    skip_quality_gate(monkeypatch)  # a one-line test PDF reads as "too bright"
    session = search(asha_client, account)
    row = by_gmail(page_rows(asha.id, session["id"]))["m000"]
    process(asha_client, session["id"], [row.id])
    with user_session(asha.id) as db:
        invoice_id = db.scalar(
            select(Invoice.id)
            .join(Document, Document.id == Invoice.document_id)
            .where(Document.mail_message_id == row.id)
        )
    assert invoice_id is not None
    return invoice_id


EXPECTED_SOURCE = {
    "from_name": "Shop 0",
    "from_email": "billing@shop0.ae",
    "subject": "Your invoice 0",
    "sent_at": "2026-11-12T09:30:00Z",
}


def test_the_invoice_shows_its_source_email(
    imported_invoice: uuid.UUID, asha_client: TestClient
) -> None:
    detail = asha_client.get(f"/invoices/{imported_invoice}").json()
    assert detail["source"] == "gmail"
    assert detail["source_email"] == EXPECTED_SOURCE


def test_another_user_cant_see_imported_documents(
    imported_invoice: uuid.UUID, ben: User, ben_client: TestClient
) -> None:
    assert ben_client.get(f"/invoices/{imported_invoice}").status_code == 404
    assert documents(ben.id) == []
    with user_session(ben.id) as db:
        assert db.scalars(select(Batch)).all() == []


def test_the_admin_viewing_as_the_user_sees_no_source_email(
    imported_invoice: uuid.UUID, db: Session, asha: User
) -> None:
    make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)
    with signed_in("root@example.com") as admin_client:
        started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
        assert started.status_code == 200, started.text
        response = admin_client.get(f"/invoices/{imported_invoice}")
        assert response.status_code == 200, response.text
        assert response.json()["source_email"] is None


def test_disconnecting_and_keeping_data_keeps_the_source_email(
    imported_invoice: uuid.UUID, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    with user_session(asha.id) as db:
        row = db.get(ConnectedAccount, account)
        assert row is not None
        db.delete(row)  # what disconnecting with "keep" does once Google has revoked
        db.commit()
    (document,) = documents(asha.id)
    assert (document.connected_account_id, document.mail_message_id) == (None, None)
    detail = asha_client.get(f"/invoices/{imported_invoice}").json()
    assert detail["source_email"] == EXPECTED_SOURCE


def test_logs_carry_no_email_content(
    importer: tuple[ImportGmail, FakeRender, list[uuid.UUID]],
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG", logger="app")
    session = search(asha_client, account)
    process(asha_client, session["id"], [r.id for r in page_rows(asha.id, session["id"])])
    for record in caplog.records:
        message = record.getMessage()
        assert SECRET_BODY not in message
        assert "shop0.ae" not in message and "Your invoice" not in message

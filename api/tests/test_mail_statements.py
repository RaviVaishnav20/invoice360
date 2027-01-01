# ruff: noqa: F811 - the fixtures imported from test_mail_review are used as parameters
"""Statements and protected PDFs from Gmail (S-32.2, architecture §8.4, §9.2).

- the sender of an email names its bank, and that bank's saved passwords are tried first;
- a statement email's CSV or Excel attachment is imported for the statement pipeline, and one
  with nothing attached is `failed`, never rendered;
- a statement from an always-process sender is decided and imported with no click, unlocked with
  the saved password and read as a statement.

Gmail and the AI are never called: a fake Gmail and recorded answers stand in.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlsplit

import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.documents import service
from app.google import importing, tasks
from app.google.gmail import MESSAGES_URL
from app.google.label import label_page
from app.models import Account, Document, DocumentPassword, DocumentStatus, MailMessage, User
from app.passwords.banks import bank_from_sender
from app.passwords.unlock import bank_for, candidates
from app.registry.seed import seed_types
from tests.pipeline_helpers import enbd_csv, fake_email_label, fake_identify, fake_triage
from tests.test_mail_import import FakeRender, _attachment, _html, _plain, documents, pdf_with
from tests.test_mail_review import (  # noqa: F401 - fixtures used by name
    FakeGmail,
    asha,
    asha_client,
    b64,
    clock,
    connect,
    gmail,
    gmail_auth,
    search,
)
from tests.test_preprocess_pdf import AES_256

SCHEMAS = get_settings().schemas_path
SENT = dt.datetime(2026, 12, 3, 6, 15, tzinfo=dt.UTC)
SECRET = "Zq7kPw3x"  # noqa: S105 - a test value; must never show up anywhere
OTHER = "Mn4rTb8v"

ENBD = "Emirates NBD <estatements@emiratesnbd.com>"
HDFC = "HDFC Bank InstaAlerts <alerts@hdfcbank.net>"
SHOP = "Shop <billing@shop.ae>"


def locked_statement(password: str = SECRET) -> bytes:
    """A one-page statement PDF that needs `password` to open."""
    with pymupdf.open(stream=pdf_with("Emirates NBD credit card statement"), filetype="pdf") as pdf:
        return bytes(pdf.tobytes(encryption=AES_256, user_pw=password, owner_pw="owner-secret"))


LOCKED = locked_statement()
CSV = enbd_csv()
INVOICE = pdf_with("Tax invoice")


def _message(index: int, sender: str, subject: str, parts: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": f"m{index:03d}",
        "threadId": f"t{index:03d}",
        "snippet": subject,
        "internalDate": str(int(SENT.timestamp() * 1000)),
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
                gmail_auth(sender),
            ],
            "parts": parts,
        },
    }


class StatementGmail(FakeGmail):
    """Emails a bank and a shop send; `messages` and `attachments` are set by each test."""

    def __init__(self, messages: list[dict[str, Any]], attachments: dict[str, bytes]) -> None:
        super().__init__(total=0)
        self.messages = messages
        self.attachments = attachments

    def get_json(self, url: str, bearer: str, max_bytes: int = 0) -> dict[str, Any]:
        path = urlsplit(url).path.removeprefix(urlsplit(MESSAGES_URL).path)
        if "/attachments/" not in path:
            return super().get_json(url, bearer, max_bytes)
        self.urls.append(url)
        data = self.attachments[path.rsplit("/", 1)[1]]
        return {"size": len(data), "data": b64(data)}


def label(item: int, kind: str, **fields: Any) -> dict[str, Any]:
    return {
        "item": item,
        "kind": kind,
        "merchant": fields.get("merchant"),
        "amount": fields.get("amount"),
        "currency": fields.get("currency"),
        "key_detail": None,
        "reference": None,
        "bank": fields.get("bank"),
        "last4": fields.get("last4"),
        "reason": "test",
        "confidence": "high",
    }


@pytest.fixture
def seeded(db: Session) -> Session:
    seed_types(db, SCHEMAS)
    db.commit()
    return db


@pytest.fixture
def importing_on(gmail: FakeGmail, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeRender]:
    monkeypatch.setattr(tasks, "IMPORT_PROCESSED", True)
    render = FakeRender()
    monkeypatch.setattr(importing, "render_email", render)
    yield render


def use_gmail(
    monkeypatch: pytest.MonkeyPatch, messages: list[dict[str, Any]], attachments: dict[str, bytes]
) -> StatementGmail:
    fake = StatementGmail(messages, attachments)
    monkeypatch.setattr(tasks, "make_http", lambda: fake)
    return fake


def add_account(user_id: uuid.UUID, bank: str = "Emirates NBD", last4: str = "4821") -> uuid.UUID:
    with user_session(user_id) as db:
        account = Account(
            user_id=user_id,
            status="active",
            bank=bank,
            country="AE",
            type="credit_card",
            last4=last4,
            currency="AED",
        )
        db.add(account)
        db.commit()
        return account.id


def save_password(client: TestClient, **body: Any) -> None:
    response = client.post("/passwords", json=body)
    assert response.status_code == 201, response.text


def always_process(client: TestClient, sender: str) -> None:
    response = client.put("/mail/sender-rules", json={"sender": sender, "rule": "always_process"})
    assert response.status_code == 200, response.text


def rows_of(user_id: uuid.UUID) -> dict[str, MailMessage]:
    with user_session(user_id) as db:
        return {r.gmail_message_id: r for r in db.scalars(select(MailMessage))}


def gmail_document(user_id: uuid.UUID, source_email: dict[str, Any], name: str) -> Document:
    return Document(
        user_id=user_id,
        source_channel="gmail",
        original_filename=name,
        mime="application/pdf",
        size_bytes=1,
        sha256=uuid.uuid4().hex * 2,
        status=DocumentStatus.QUEUED,
        source_email=source_email,
    )


# --- The sender's bank ---


@pytest.mark.parametrize(
    ("from_email", "from_name", "bank"),
    [
        ("estatements@emiratesnbd.com", None, "Emirates NBD"),
        ("alerts@hdfcbank.net", "HDFC Bank InstaAlerts", "HDFC Bank"),
        ("cc.statements@mail.hdfcbank.com", None, "HDFC Bank"),  # a subdomain
        ("statements@fab.ae", None, "First Abu Dhabi Bank"),  # a short name, whole word
        ("noreply@bank-mail.example", "FAB e-Statements", "First Abu Dhabi Bank"),  # by name
        ("orders@fabhotels.com", "FabHotels", None),  # "fab" only as part of a word
        ("hdfc@gmail.com", None, None),  # the part before the @ is not used
        ("billing@shop.ae", "Shop", None),
        (None, None, None),
    ],
)
def test_the_sender_names_its_bank(
    from_email: str | None, from_name: str | None, bank: str | None
) -> None:
    banks = ["Emirates NBD", "HDFC Bank", "First Abu Dhabi Bank"]
    assert bank_from_sender(from_email, from_name, banks) == bank


def test_the_senders_banks_passwords_are_tried_first(asha: User, asha_client: TestClient) -> None:
    save_password(asha_client, bank="FAB", password=OTHER)
    save_password(asha_client, bank="Emirates NBD", password=SECRET)
    save_password(asha_client, bank="HDFC Bank", password=OTHER)
    with user_session(asha.id) as db:
        # Used recently, FAB's would come first; the sender's bank wins over that.
        db.execute(
            update(DocumentPassword)
            .where(DocumentPassword.bank == "FAB")
            .values(last_used_at=dt.datetime.now(dt.UTC))
        )
        source = {"from_name": "Emirates NBD", "from_email": "estatements@emiratesnbd.com"}
        document = gmail_document(asha.id, source, "Statement_Nov.pdf")
        db.add(document)
        db.flush()
        assert bank_for(db, document) == "Emirates NBD"
        found = candidates(db, document)
        by_id = {r.id: r.bank for r in db.scalars(select(DocumentPassword))}
        assert [by_id[c.row_id] for c in found] == ["Emirates NBD", "FAB", "HDFC Bank"]

        # The sender wins over a file name that names another bank.
        named = gmail_document(asha.id, source, "HDFC_statement.pdf")
        db.add(named)
        db.flush()
        assert bank_for(db, named) == "Emirates NBD"

        # A sender that names no bank: the file name decides, as for an upload.
        shop = gmail_document(asha.id, {"from_email": "billing@shop.ae"}, "HDFC_statement.pdf")
        db.add(shop)
        db.flush()
        assert bank_for(db, shop) == "HDFC Bank"
        db.rollback()


# --- Importing a statement email ---


def test_a_statement_email_imports_its_spreadsheet_and_never_renders(
    monkeypatch: pytest.MonkeyPatch,
    importing_on: FakeRender,
    asha: User,
    asha_client: TestClient,
) -> None:
    started: list[uuid.UUID] = []
    monkeypatch.setattr(service, "start_pipeline", lambda _user, doc: started.append(doc))
    use_gmail(
        monkeypatch,
        [
            _message(
                0,
                ENBD,
                "Your account statement",
                [_plain("Statement attached"), _attachment("c0", "statement.csv", "text/csv", CSV)],
            ),
            _message(1, HDFC, "Your e-statement is ready", [_html("<p>Log in to view it</p>")]),
            _message(
                2,
                SHOP,
                "Your invoice",
                [
                    _plain("Invoice attached"),
                    _attachment("c2", "items.csv", "text/csv", CSV),  # not a statement email
                ],
            ),
        ],
        {"c0": CSV, "c2": CSV},
    )
    fake_email_label(
        monkeypatch,
        {
            "items": [
                label(1, "statement", merchant="Emirates NBD", bank="Emirates NBD"),
                label(2, "statement", merchant="HDFC Bank", bank="HDFC Bank"),
                label(3, "invoice", merchant="Shop", amount="20.00", currency="AED"),
            ]
        },
    )
    account = connect(asha.id)
    session = search(asha_client, account)
    rows = rows_of(asha.id)
    response = asha_client.post(
        f"/mail/sessions/{session['id']}/decisions",
        json={"action": "process", "ids": [str(r.id) for r in rows.values()]},
    )
    assert response.status_code == 200, response.text

    docs = {(d.mail_message_id, d.original_filename, d.mime) for d in documents(asha.id)}
    assert docs == {
        (rows["m000"].id, "statement.csv", "text/csv"),
        (rows["m002"].id, "email.pdf", "application/pdf"),  # its CSV isn't taken
    }
    assert len(started) == 2
    assert [c.subject for c in importing_on.calls] == ["Your invoice"]
    after = rows_of(asha.id)
    assert (after["m000"].import_status, after["m000"].import_error) == ("done", None)
    assert (after["m001"].import_status, after["m001"].import_error) == (
        "failed",
        importing.NO_STATEMENT,
    )
    assert after["m002"].import_status == "done"


# --- Always process: the acceptance criterion ---


def test_next_months_statement_imports_with_no_action(
    monkeypatch: pytest.MonkeyPatch,
    seeded: Session,
    importing_on: FakeRender,
    asha: User,
    asha_client: TestClient,
) -> None:
    """With the password saved and the sender on Always process, the statement is decided,
    imported, unlocked and read as a statement without a click."""
    card = add_account(asha.id)
    save_password(asha_client, account_id=str(card), password=SECRET)
    save_password(asha_client, bank="HDFC Bank", password=OTHER)
    always_process(asha_client, "estatements@emiratesnbd.com")
    always_process(asha_client, "billing@shop.ae")
    fake_triage(monkeypatch, "enbd_card_statement")
    fake_identify(monkeypatch, "enbd_card")
    use_gmail(
        monkeypatch,
        [
            _message(
                0,
                ENBD,
                "Your credit card statement",
                [
                    _plain("Your statement is attached"),
                    _attachment("s0", "Statement_Dec.pdf", "application/pdf", LOCKED),
                ],
            ),
            _message(
                1,
                SHOP,
                "Your invoice",
                [_plain("Invoice"), _attachment("i1", "inv.pdf", "application/pdf", INVOICE)],
            ),
            _message(
                2,
                HDFC,
                "Your statement",
                [_plain("Attached"), _attachment("s2", "hdfc.pdf", "application/pdf", LOCKED)],
            ),
        ],
        {"s0": LOCKED, "i1": INVOICE, "s2": LOCKED},
    )
    fake_email_label(
        monkeypatch,
        {
            "items": [
                label(1, "statement", merchant="Emirates NBD", bank="Emirates NBD", last4="4821"),
                label(2, "invoice", merchant="Shop", amount="20.00", currency="AED"),
                label(3, "statement", merchant="HDFC Bank", bank="HDFC Bank"),
            ]
        },
    )
    account = connect(asha.id)

    search(asha_client, account)  # the page loads; nothing is clicked

    rows = rows_of(asha.id)
    enbd = rows["m000"]
    assert (enbd.decision, enbd.decided_by, enbd.import_status) == (
        "processed",
        "sender_rule",
        "done",
    )
    # An always-process sender's invoice is only ticked, for the user to process.
    assert (rows["m001"].decision, rows["m001"].ticked) == (None, True)
    # A statement from a sender with no rule waits for the user.
    assert (rows["m002"].decision, rows["m002"].import_status) == (None, None)

    [document] = documents(asha.id)
    assert document.mail_message_id == enbd.id
    assert document.status == DocumentStatus.PROCESSED
    assert document.doc_kind == "card_statement"
    assert document.account_id == card
    with user_session(asha.id) as db:
        saved = {r.account_id: r.last_used_at for r in db.scalars(select(DocumentPassword))}
    assert saved[card] is not None  # opened with the ENBD card's password

    # Loading the page again, or labelling it again, imports nothing more.
    label_page(asha.id, enbd.session_id or uuid.uuid4(), enbd.page_no or 1)
    # A decided email isn't sent to the quick read again: the other two are items 1 and 2 now.
    fake_email_label(
        monkeypatch,
        {
            "items": [
                label(1, "invoice", merchant="Shop", amount="20.00", currency="AED"),
                label(2, "statement", merchant="HDFC Bank", bank="HDFC Bank"),
            ]
        },
    )
    search(asha_client, account)
    assert [d.id for d in documents(asha.id)] == [document.id]
    relisted = {r.gmail_message_id: r for r in rows_of(asha.id).values()}
    assert relisted["m000"].import_status == "done"


def test_without_the_password_it_waits_for_one(
    monkeypatch: pytest.MonkeyPatch,
    seeded: Session,
    importing_on: FakeRender,
    asha: User,
    asha_client: TestClient,
) -> None:
    add_account(asha.id)
    save_password(asha_client, bank="Emirates NBD", password=OTHER)
    always_process(asha_client, "estatements@emiratesnbd.com")
    use_gmail(
        monkeypatch,
        [
            _message(
                0,
                ENBD,
                "Your statement",
                [_plain("Attached"), _attachment("s0", "Statement.pdf", "application/pdf", LOCKED)],
            )
        ],
        {"s0": LOCKED},
    )
    fake_email_label(
        monkeypatch, {"items": [label(1, "statement", merchant="Emirates NBD", bank="ENBD")]}
    )
    search(asha_client, connect(asha.id))
    [document] = documents(asha.id)
    assert document.status == DocumentStatus.PASSWORD_NEEDED


def test_the_password_never_appears_in_logs(
    monkeypatch: pytest.MonkeyPatch,
    seeded: Session,
    importing_on: FakeRender,
    asha: User,
    asha_client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    card = add_account(asha.id)
    save_password(asha_client, account_id=str(card), password=SECRET)
    always_process(asha_client, "estatements@emiratesnbd.com")
    fake_triage(monkeypatch, "enbd_card_statement")
    use_gmail(
        monkeypatch,
        [
            _message(
                0,
                ENBD,
                "Statement",
                [_plain("Attached"), _attachment("s0", "s.pdf", "application/pdf", LOCKED)],
            )
        ],
        {"s0": LOCKED},
    )
    fake_email_label(monkeypatch, {"items": [label(1, "statement", bank="Emirates NBD")]})
    search(asha_client, connect(asha.id))
    assert SECRET not in caplog.text
    assert "estatements@emiratesnbd.com" not in caplog.text

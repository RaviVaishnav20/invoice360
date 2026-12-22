"""Saved statement passwords: write-only API, encryption, unlocking PDFs, log safety, isolation
(S-24.2, architecture §9.2, §15)."""

import logging
import uuid
from collections.abc import Iterator
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import Session

from app.config import APP_ADMIN_ROLE
from app.crypto import decrypt, encrypt, generate_key
from app.db import get_engine, user_session
from app.models import Document, DocumentEvent, DocumentPassword, DocumentStatus, User, UserRole
from app.passwords.banks import bank_from_filename, same_bank
from app.passwords.service import (
    ACCOUNT_OR_BANK,
    DUPLICATE_ACCOUNT,
    DUPLICATE_BANK,
    HINT_HAS_PASSWORD,
    NO_PASSWORD_WHEN_ASKING,
    PASSWORD_REQUIRED,
    UNKNOWN_ACCOUNT,
)
from app.passwords.unlock import candidates
from app.storage import get_storage
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.pipeline_helpers import status_of, upload
from tests.test_preprocess_pdf import encrypted_pdf, pages_of

# The statement passwords in these tests; they must never show up anywhere.
SECRET = "Zq7kPw3x"  # noqa: S105 - a test value
OTHER = "Mn4rTb8v"


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db, email="asha@example.com", name="Asha")


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


@pytest.fixture
def admin(db: Session) -> User:
    return make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


@pytest.fixture
def ben_client(ben: User) -> Iterator[TestClient]:
    with signed_in(ben.email) as client:
        yield client


@pytest.fixture
def admin_client(admin: User) -> Iterator[TestClient]:
    with signed_in(admin.email) as client:
        yield client


def add_account(client: TestClient, bank: str = "Emirates NBD", last4: str = "4821") -> str:
    response = client.post(
        "/accounts",
        json={
            "bank": bank,
            "country": "AE",
            "type": "credit_card",
            "last4": last4,
            "currency": "AED",
        },
    )
    assert response.status_code == 201, response.text
    account_id: str = response.json()["id"]
    return account_id


def save(client: TestClient, **body: Any) -> dict[str, Any]:
    response = client.post("/passwords", json=body)
    assert response.status_code == 201, response.text
    saved: dict[str, Any] = response.json()
    return saved


def rows_of(user_id: uuid.UUID) -> list[DocumentPassword]:
    with user_session(user_id) as db:
        return list(db.scalars(select(DocumentPassword)))


def statement(password: str = SECRET) -> bytes:
    return encrypted_pdf(user_pw=password)


def needs_password(data: bytes) -> bool:
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        return bool(pdf.needs_pass)


# --- Row-level security and the admin ---


def _make_row(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    row = DocumentPassword(
        user_id=user_id, bank="FAB", encrypted_password=encrypt("x"), ask_every_time=False
    )
    db.add(row)
    db.flush()
    return row.id


def test_document_passwords_are_isolated(clean_state: None) -> None:
    assert_isolated("document_passwords", _make_row)


def test_app_admin_has_no_access(asha: User) -> None:
    with user_session(asha.id) as session:
        _make_row(session, asha.id)
        session.commit()
    for statement_sql in (
        "SELECT 1 FROM document_passwords",
        "UPDATE document_passwords SET hint = 'x'",
        "DELETE FROM document_passwords",
    ):
        with get_engine().connect() as conn, conn.begin():
            conn.execute(text(f"SET LOCAL ROLE {APP_ADMIN_ROLE}"))
            with pytest.raises(ProgrammingError, match="permission denied"):
                conn.execute(text(statement_sql))


def test_no_admin_view_shows_passwords(owner_engine: Any) -> None:
    with owner_engine.connect() as conn:
        views = conn.scalars(
            text(
                "SELECT DISTINCT view_name FROM information_schema.view_table_usage "
                "WHERE table_name = 'document_passwords'"
            )
        ).all()
    assert views == []


def test_an_admin_viewing_as_the_user_is_refused(
    asha: User, asha_client: TestClient, admin_client: TestClient
) -> None:
    save(asha_client, bank="FAB", password=SECRET, hint="Date of birth")
    [row] = asha_client.get("/passwords").json()
    started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert started.status_code == 200, started.text
    assert admin_client.get("/passwords").status_code == 403
    assert admin_client.post("/passwords", json={"bank": "X", "password": "y"}).status_code == 403
    assert admin_client.put(f"/passwords/{row['id']}", json={"password": "y"}).status_code == 403
    assert admin_client.delete(f"/passwords/{row['id']}").status_code == 403


def test_another_users_password_cant_be_seen_changed_or_deleted(
    asha_client: TestClient, ben_client: TestClient, asha: User
) -> None:
    save(asha_client, bank="FAB", password=SECRET)
    [row] = asha_client.get("/passwords").json()
    assert ben_client.get("/passwords").json() == []
    assert ben_client.put(f"/passwords/{row['id']}", json={"password": OTHER}).status_code == 404
    assert ben_client.delete(f"/passwords/{row['id']}").status_code == 404
    [stored] = rows_of(asha.id)
    assert stored.encrypted_password is not None and decrypt(stored.encrypted_password) == SECRET


def test_a_password_cant_be_saved_for_another_users_account(
    asha_client: TestClient, ben_client: TestClient
) -> None:
    bens_account = add_account(ben_client)
    response = asha_client.post("/passwords", json={"account_id": bens_account, "password": SECRET})
    assert response.status_code == 400
    assert response.json() == {"detail": UNKNOWN_ACCOUNT}


# --- Encryption and the write-only API ---


def test_a_saved_password_is_encrypted_and_round_trips(asha: User, asha_client: TestClient) -> None:
    save(asha_client, bank="Emirates NBD", password=SECRET)
    [row] = rows_of(asha.id)
    assert row.encrypted_password is not None
    assert SECRET not in row.encrypted_password
    assert decrypt(row.encrypted_password) == SECRET
    assert SECRET not in repr(row)
    # A token made with another key is not readable with the app key.
    assert decrypt(encrypt(SECRET, key=(key := generate_key())), key=key) == SECRET


def test_the_api_never_returns_the_password(asha: User, asha_client: TestClient) -> None:
    account_id = add_account(asha_client)
    created = asha_client.post(
        "/passwords", json={"account_id": account_id, "password": SECRET, "hint": "Card PIN + DOB"}
    )
    assert created.status_code == 201
    assert created.json() == {"status": "saved", "hint": "Card PIN + DOB"}

    listed = asha_client.get("/passwords")
    [row] = listed.json()
    assert set(row) == {
        "id",
        "account_id",
        "bank",
        "hint",
        "ask_every_time",
        "last_used_at",
        "updated_at",
    }
    assert (row["account_id"], row["bank"], row["hint"], row["ask_every_time"]) == (
        account_id,
        "Emirates NBD",
        "Card PIN + DOB",
        False,
    )

    replaced = asha_client.put(f"/passwords/{row['id']}", json={"password": OTHER})
    assert replaced.json() == {"status": "saved", "hint": None}
    [stored] = rows_of(asha.id)
    assert stored.encrypted_password is not None and decrypt(stored.encrypted_password) == OTHER

    token = stored.encrypted_password
    for response in (created, listed, replaced, asha_client.get("/passwords")):
        assert SECRET not in response.text
        assert OTHER not in response.text
        assert token not in response.text


def test_refusals_never_repeat_the_password(
    asha_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    hint = asha_client.post(
        "/passwords", json={"bank": "FAB", "password": SECRET, "hint": f"it is {SECRET.lower()}"}
    )
    assert hint.status_code == 400
    assert hint.json() == {"detail": HINT_HAS_PASSWORD}
    too_long = asha_client.post("/passwords", json={"bank": "FAB", "password": SECRET * 20})
    assert too_long.status_code == 422
    no_target = asha_client.post("/passwords", json={"password": SECRET})
    assert no_target.json() == {"detail": ACCOUNT_OR_BANK}
    bad_type = asha_client.post("/passwords", json={"bank": ["FAB"], "password": SECRET})
    assert bad_type.status_code == 422
    asking = asha_client.post(
        "/passwords", json={"bank": "FAB", "password": SECRET, "ask_every_time": True}
    )
    assert asking.json() == {"detail": NO_PASSWORD_WHEN_ASKING}
    for body in (hint.text, too_long.text, no_target.text, bad_type.text, asking.text, caplog.text):
        assert SECRET not in body
        assert SECRET.lower() not in body


def test_ask_every_time_keeps_no_password(asha: User, asha_client: TestClient) -> None:
    missing = asha_client.post("/passwords", json={"bank": "HDFC Bank"})
    assert missing.json() == {"detail": PASSWORD_REQUIRED}
    assert save(asha_client, bank="HDFC Bank", ask_every_time=True, hint="Name + DOB") == {
        "status": "saved",
        "hint": "Name + DOB",
    }
    [row] = rows_of(asha.id)
    assert (row.encrypted_password, row.ask_every_time) == (None, True)
    # Switching to a saved password, and back.
    asha_client.put(f"/passwords/{row.id}", json={"password": SECRET})
    assert rows_of(asha.id)[0].ask_every_time is False
    asha_client.put(f"/passwords/{row.id}", json={"ask_every_time": True})
    assert rows_of(asha.id)[0].encrypted_password is None


def test_the_database_keeps_password_and_ask_every_time_apart(asha: User) -> None:
    with user_session(asha.id) as session:
        session.add(DocumentPassword(user_id=asha.id, bank="FAB", ask_every_time=False))
        with pytest.raises(DBAPIError):
            session.commit()
    with user_session(asha.id) as session:
        session.add(
            DocumentPassword(user_id=asha.id, encrypted_password=encrypt("x"), ask_every_time=False)
        )
        with pytest.raises(DBAPIError):  # neither an account nor a bank
            session.commit()


def test_one_password_per_account_and_per_bank(asha_client: TestClient) -> None:
    account_id = add_account(asha_client)
    save(asha_client, account_id=account_id, password=SECRET)
    again = asha_client.post("/passwords", json={"account_id": account_id, "password": OTHER})
    assert again.json() == {"detail": DUPLICATE_ACCOUNT}
    save(asha_client, bank="Emirates NBD", password=SECRET)  # the bank's own, beside the card's
    bank_again = asha_client.post("/passwords", json={"bank": " emirates  nbd ", "password": OTHER})
    assert bank_again.json() == {"detail": DUPLICATE_BANK}
    assert [(p["bank"], p["account_id"] is None) for p in asha_client.get("/passwords").json()] == [
        ("Emirates NBD", True),
        ("Emirates NBD", False),
    ]


def test_delete(asha: User, asha_client: TestClient) -> None:
    save(asha_client, bank="FAB", password=SECRET)
    [row] = asha_client.get("/passwords").json()
    assert asha_client.delete(f"/passwords/{row['id']}").status_code == 204
    assert rows_of(asha.id) == []
    assert asha_client.delete(f"/passwords/{row['id']}").status_code == 404
    assert asha_client.put(f"/passwords/{uuid.uuid4()}", json={"password": "x"}).status_code == 404


# --- Which bank a file is from ---

BANKS = ["Emirates NBD", "HDFC Bank", "FAB", "Abu Dhabi Islamic Bank", "Dubai Islamic Bank"]


@pytest.mark.parametrize(
    ("filename", "bank"),
    [
        ("EmiratesNBD_Statement_Nov.pdf", "Emirates NBD"),
        ("ENBD-estatement-2026-11.pdf", "Emirates NBD"),
        ("emirates nbd credit card.pdf", "Emirates NBD"),
        ("HDFC_CC_Statement.pdf", "HDFC Bank"),
        ("hdfcbank-acct.pdf", "HDFC Bank"),
        ("FAB statement.pdf", "FAB"),
        ("ADIB_eStatement.pdf", "Abu Dhabi Islamic Bank"),
        ("DIB_eStatement.pdf", "Dubai Islamic Bank"),
        ("fabric-invoice.pdf", None),
        ("statement.pdf", None),
        (None, None),
    ],
)
def test_bank_from_filename(filename: str | None, bank: str | None) -> None:
    assert bank_from_filename(filename, BANKS) == bank


def test_same_bank() -> None:
    assert same_bank("HDFC", "HDFC Bank")
    assert same_bank("ENBD", "Emirates NBD")
    assert not same_bank("ADIB", "DIB")


# --- Unlocking ---


def test_the_acceptance_example(asha: User, asha_client: TestClient) -> None:
    """A saved password unlocks that bank's encrypted PDF, and the file stays encrypted."""
    account_id = add_account(asha_client)
    save(asha_client, account_id=account_id, password=SECRET)
    data = statement()

    document_id = upload(asha_client, data, "EmiratesNBD_Statement_Nov.pdf")

    assert status_of(asha.id, document_id) == DocumentStatus.PROCESSED
    pages = pages_of(asha.id, document_id)
    assert len(pages) == 2 and pages[1].text is not None and "Total AED 40.95" in pages[1].text
    [row] = rows_of(asha.id)
    assert row.last_used_at is not None
    with user_session(asha.id) as db:
        document = db.get(Document, document_id)
        assert document is not None and document.original_key is not None
        with get_storage().open(document.original_key) as f:
            stored = f.read()
    assert stored == data and needs_password(stored)


def test_a_wrong_password_leaves_it_at_password_needed(asha: User, asha_client: TestClient) -> None:
    save(asha_client, bank="Emirates NBD", password=OTHER)
    document_id = upload(asha_client, statement(), "ENBD_statement.pdf")
    assert status_of(asha.id, document_id) == DocumentStatus.PASSWORD_NEEDED
    assert rows_of(asha.id)[0].last_used_at is None


def test_an_unknown_bank_tries_the_users_other_passwords(
    asha: User, asha_client: TestClient
) -> None:
    save(asha_client, bank="FAB", password=OTHER)
    save(asha_client, bank="HDFC Bank", password=SECRET)
    document_id = upload(asha_client, statement(), "statement.pdf")
    assert status_of(asha.id, document_id) == DocumentStatus.PROCESSED


def test_the_banks_own_passwords_are_tried_first(asha: User, asha_client: TestClient) -> None:
    save(asha_client, bank="FAB", password=OTHER)
    save(asha_client, bank="HDFC Bank", password=OTHER)
    card = add_account(asha_client, bank="HDFC Bank", last4="7788")
    save(asha_client, account_id=card, password=SECRET)
    save(asha_client, bank="Mashreq", ask_every_time=True)
    with user_session(asha.id) as db:
        document = Document(
            user_id=asha.id,
            source_channel="upload",
            original_filename="HDFC_CC_Statement.pdf",
            mime="application/pdf",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status=DocumentStatus.QUEUED,
        )
        db.add(document)
        db.flush()
        found = candidates(db, document)
        by_id = {r.id: r for r in db.scalars(select(DocumentPassword))}
    banks = [(by_id[c.row_id].bank, by_id[c.row_id].account_id is not None) for c in found]
    # The HDFC card's password, then HDFC's own, then the rest; "ask every time" has none.
    assert banks == [(None, True), ("HDFC Bank", False), ("FAB", False)]


def test_another_users_password_is_never_tried(
    asha: User, asha_client: TestClient, ben_client: TestClient
) -> None:
    save(ben_client, bank="Emirates NBD", password=SECRET)
    document_id = upload(asha_client, statement(), "ENBD_statement.pdf")
    assert status_of(asha.id, document_id) == DocumentStatus.PASSWORD_NEEDED


def test_a_password_saved_with_another_key_is_skipped(asha: User, asha_client: TestClient) -> None:
    with user_session(asha.id) as db:
        db.add(
            DocumentPassword(
                user_id=asha.id,
                bank="Emirates NBD",
                encrypted_password=encrypt(SECRET, key=generate_key()),
                ask_every_time=False,
            )
        )
        db.commit()
    save(asha_client, bank="FAB", password=SECRET)
    document_id = upload(asha_client, statement(), "ENBD_statement.pdf")
    assert status_of(asha.id, document_id) == DocumentStatus.PROCESSED


def test_the_password_never_appears_in_logs_or_events(
    asha: User,
    asha_client: TestClient,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)  # every logger, every level
    save(asha_client, bank="FAB", password=OTHER)  # a wrong one is tried, and logged about
    account_id = add_account(asha_client)
    save(asha_client, account_id=account_id, password=SECRET, hint="Card member DOB")
    opened = upload(asha_client, statement(), "ENBD_statement.pdf")
    locked = upload(asha_client, statement("not-saved-1"), "ENBD_other.pdf")
    assert status_of(asha.id, opened) == DocumentStatus.PROCESSED
    assert status_of(asha.id, locked) == DocumentStatus.PASSWORD_NEEDED

    with user_session(asha.id) as db:
        events = " ".join(str(e.details) for e in db.scalars(select(DocumentEvent)))
    out, err = capfd.readouterr()
    assert "unlock:" in caplog.text  # the unlock did log, just never the password
    for captured in (caplog.text, out, err, events):
        for password in (SECRET, OTHER):
            assert password not in captured


def test_an_account_and_its_password_go_together(asha: User, asha_client: TestClient) -> None:
    account_id = add_account(asha_client)
    save(asha_client, account_id=account_id, password=SECRET)
    with user_session(asha.id) as db:
        db.execute(text("DELETE FROM accounts"))
        db.commit()
    assert rows_of(asha.id) == []

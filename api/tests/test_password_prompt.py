"""The "password needed" prompt: the user types a PDF's password when no saved one opens it
(S-24.3, architecture §9.2)."""

import logging
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.models import Document, DocumentEvent, DocumentStatus, User, UserRole
from app.passwords import one_time
from app.passwords.prompt import MAX_ATTEMPTS, NOT_NEEDED, TOO_MANY_TRIES, WRONG_PASSWORD
from app.passwords.service import ACCOUNT_OR_BANK, HINT_HAS_PASSWORD
from app.redis_client import get_redis
from app.storage import get_storage
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import status_of, upload
from tests.test_passwords import (
    OTHER,
    SECRET,
    add_account,
    needs_password,
    rows_of,
    save,
    statement,
)
from tests.test_preprocess_pdf import digital_pdf, pages_of

S = DocumentStatus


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


def give(client: TestClient, document_id: uuid.UUID, **body: Any) -> Any:
    return client.post(f"/documents/{document_id}/password", json=body)


def locked(client: TestClient, user: User, name: str = "ENBD_Statement_Nov.pdf") -> uuid.UUID:
    document_id = upload(client, statement(), name)
    assert status_of(user.id, document_id) == S.PASSWORD_NEEDED
    return document_id


def document_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        document = db.get(Document, document_id)
        assert document is not None
        return document


# --- The prompt in the document's detail ---


def test_the_detail_carries_the_prompt_only_while_a_password_is_needed(
    asha: User, asha_client: TestClient
) -> None:
    account_id = add_account(asha_client)
    save(asha_client, bank="Emirates NBD", ask_every_time=True, hint="Card member DOB")
    document_id = locked(asha_client, asha)

    detail = asha_client.get(f"/documents/{document_id}").json()

    assert detail["rejection_reason"] == "Password protected. Enter its password to open it."
    assert detail["password"] == {
        "bank": "Emirates NBD",
        "account_id": account_id,
        "hint": "Card member DOB",
        "ask_every_time": True,
        "attempts_left": MAX_ATTEMPTS,
    }
    other = upload(asha_client, digital_pdf(), "bill.pdf")
    assert asha_client.get(f"/documents/{other}").json()["password"] is None


def test_an_unknown_bank_gives_an_empty_prompt(asha: User, asha_client: TestClient) -> None:
    document_id = locked(asha_client, asha, "statement.pdf")
    prompt = asha_client.get(f"/documents/{document_id}").json()["password"]
    assert prompt == {
        "bank": None,
        "account_id": None,
        "hint": None,
        "ask_every_time": False,
        "attempts_left": MAX_ATTEMPTS,
    }


# --- Giving the password ---


def test_the_acceptance_example(asha: User, asha_client: TestClient) -> None:
    """Entering and saving a password once means next month's statement unlocks by itself."""
    account_id = add_account(asha_client)
    november = locked(asha_client, asha, "ENBD_Statement_Nov.pdf")

    response = give(
        asha_client, november, password=SECRET, save=True, account_id=account_id, hint="PIN"
    )

    assert response.status_code == 200, response.text
    assert response.json()["password"] is None
    assert status_of(asha.id, november) == S.PROCESSED
    [row] = rows_of(asha.id)
    assert str(row.account_id) == account_id and row.hint == "PIN"
    assert row.last_used_at is not None

    december = upload(asha_client, statement(), "ENBD_Statement_Dec.pdf")
    assert status_of(asha.id, december) == S.PROCESSED


def test_the_file_stays_encrypted_on_disk(asha: User, asha_client: TestClient) -> None:
    data = statement()
    document_id = upload(asha_client, data, "ENBD_Statement_Nov.pdf")

    assert give(asha_client, document_id, password=SECRET).status_code == 200

    assert status_of(asha.id, document_id) == S.PROCESSED
    pages = pages_of(asha.id, document_id)
    assert pages[1].text is not None and "Total AED 40.95" in pages[1].text
    key = document_of(asha.id, document_id).original_key
    assert key is not None
    with get_storage().open(key) as handle:
        stored = handle.read()
    assert stored == data and needs_password(stored)


def test_without_save_it_opens_once_and_is_kept_nowhere(
    asha: User, asha_client: TestClient
) -> None:
    document_id = locked(asha_client, asha)

    assert give(asha_client, document_id, password=SECRET).status_code == 200

    assert status_of(asha.id, document_id) == S.PROCESSED
    assert rows_of(asha.id) == []
    assert get_redis().get(one_time.one_time_key(asha.id, document_id)) is None
    again = upload(asha_client, statement(), "ENBD_Statement_Dec.pdf")
    assert status_of(asha.id, again) == S.PASSWORD_NEEDED


def test_a_one_time_password_is_kept_only_encrypted(asha: User) -> None:
    document_id = uuid.uuid4()
    one_time.give(asha.id, document_id, SECRET)

    stored = get_redis().get(one_time.one_time_key(asha.id, document_id))

    assert isinstance(stored, str) and SECRET not in stored
    ttl = get_redis().ttl(one_time.one_time_key(asha.id, document_id))
    assert 0 < ttl <= one_time.ONE_TIME_TTL_SECONDS
    assert one_time.take(asha.id, document_id) == SECRET
    assert one_time.take(asha.id, document_id) is None


def test_saving_replaces_the_banks_password_that_didnt_work(
    asha: User, asha_client: TestClient
) -> None:
    save(asha_client, bank="Emirates NBD", password=OTHER, hint="Old one")
    document_id = locked(asha_client, asha)

    response = give(asha_client, document_id, password=SECRET, save=True, bank="emirates nbd")

    assert response.status_code == 200, response.text
    [row] = rows_of(asha.id)
    assert row.bank == "Emirates NBD" and row.hint is None and not row.ask_every_time
    assert status_of(asha.id, upload(asha_client, statement(), "ENBD_2.pdf")) == S.PROCESSED


def test_a_protected_invoice_uses_the_same_flow(asha: User, asha_client: TestClient) -> None:
    """An Indian telecom bill: saved for "Airtel", the next one opens by itself."""
    document_id = locked(asha_client, asha, "Airtel_Bill_Nov.pdf")

    response = give(asha_client, document_id, password=SECRET, save=True, bank="Airtel")

    assert response.status_code == 200, response.text
    assert status_of(asha.id, document_id) == S.PROCESSED
    assert (
        status_of(asha.id, upload(asha_client, statement(), "Airtel_Bill_Dec.pdf")) == S.PROCESSED
    )


# --- Wrong passwords and five tries ---


def test_a_wrong_password_says_so_and_counts(asha: User, asha_client: TestClient) -> None:
    document_id = locked(asha_client, asha)

    response = give(asha_client, document_id, password=OTHER, save=True, bank="Emirates NBD")

    assert response.status_code == 400
    assert response.json()["detail"] == WRONG_PASSWORD
    assert status_of(asha.id, document_id) == S.PASSWORD_NEEDED
    assert rows_of(asha.id) == []  # never saved
    prompt = asha_client.get(f"/documents/{document_id}").json()["password"]
    assert prompt["attempts_left"] == MAX_ATTEMPTS - 1


def test_five_wrong_passwords_then_only_replace_is_left(
    asha: User, asha_client: TestClient
) -> None:
    document_id = locked(asha_client, asha)
    for _ in range(MAX_ATTEMPTS):
        assert give(asha_client, document_id, password=OTHER).status_code == 400

    response = give(asha_client, document_id, password=SECRET)

    assert response.status_code == 429
    assert response.json()["detail"] == TOO_MANY_TRIES
    assert status_of(asha.id, document_id) == S.PASSWORD_NEEDED
    assert asha_client.get(f"/documents/{document_id}").json()["password"]["attempts_left"] == 0

    files = {"file": ("ENBD_Statement_Nov.pdf", statement(OTHER), "application/pdf")}
    replaced = asha_client.post(f"/documents/{document_id}/replace", files=files)
    assert replaced.status_code == 200, replaced.text
    assert document_of(asha.id, document_id).password_attempts == 0
    assert give(asha_client, document_id, password=OTHER).status_code == 200
    assert status_of(asha.id, document_id) == S.PROCESSED


def test_opening_starts_the_count_again(asha: User, asha_client: TestClient) -> None:
    document_id = locked(asha_client, asha)
    assert give(asha_client, document_id, password=OTHER).status_code == 400
    assert give(asha_client, document_id, password=SECRET).status_code == 200
    assert document_of(asha.id, document_id).password_attempts == 0


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"save": True}, ACCOUNT_OR_BANK),
        ({"save": True, "bank": "  "}, ACCOUNT_OR_BANK),
        ({"save": True, "bank": "ENBD", "hint": f"it is {SECRET}"}, HINT_HAS_PASSWORD),
        ({"password": ""}, "Enter the password."),
    ],
)
def test_mistakes_in_the_form_never_cost_a_try(
    asha: User, asha_client: TestClient, body: dict[str, Any], message: str
) -> None:
    document_id = locked(asha_client, asha)

    response = give(asha_client, document_id, **{"password": SECRET, **body})

    assert response.status_code == 400
    assert response.json()["detail"] == message
    assert SECRET not in response.text
    assert document_of(asha.id, document_id).password_attempts == 0


def test_only_a_document_that_needs_a_password_takes_one(
    asha: User, asha_client: TestClient
) -> None:
    document_id = upload(asha_client, digital_pdf(), "bill.pdf")
    response = give(asha_client, document_id, password=SECRET)
    assert response.status_code == 409
    assert response.json()["detail"] == NOT_NEEDED


# --- Other users, the admin, and where the password must never show up ---


def test_another_users_document_is_not_found(
    asha: User, asha_client: TestClient, ben_client: TestClient
) -> None:
    document_id = locked(asha_client, asha)
    assert give(ben_client, document_id, password=SECRET).status_code == 404
    assert document_of(asha.id, document_id).password_attempts == 0


def test_an_admin_viewing_as_the_user_is_refused(
    asha: User, asha_client: TestClient, admin_client: TestClient
) -> None:
    document_id = locked(asha_client, asha)
    started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert started.status_code == 200, started.text
    assert give(admin_client, document_id, password=SECRET).status_code == 403
    assert status_of(asha.id, document_id) == S.PASSWORD_NEEDED


def test_the_password_never_appears_in_logs_events_or_answers(
    asha: User,
    asha_client: TestClient,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    account_id = add_account(asha_client)
    first = locked(asha_client, asha)
    second = locked(asha_client, asha, "ENBD_other.pdf")
    answers = [
        give(asha_client, first, password=OTHER).text,
        give(asha_client, first, password=SECRET, save=True, account_id=account_id).text,
        give(asha_client, second, password=SECRET).text,
    ]

    with user_session(asha.id) as db:
        events = " ".join(str(e.details) for e in db.scalars(select(DocumentEvent)))
    out, err = capfd.readouterr()
    assert "password prompt:" in caplog.text
    for captured in (caplog.text, out, err, events, *answers):
        for password in (SECRET, OTHER):
            assert password not in captured

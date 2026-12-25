"""Saved passwords open documents that stopped at "password needed" (S-34.5, architecture §9.2):
saving a password in Settings queues them again, and the prompt can open one with a saved
password, picked by id."""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.crypto import encrypt
from app.db import user_session
from app.models import (
    Document,
    DocumentEvent,
    DocumentPassword,
    DocumentStatus,
    User,
    UserRole,
)
from app.passwords.prompt import MAX_ATTEMPTS, SAVED_DIDNT_OPEN
from app.passwords.requeue import requeue_password_needed
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import status_of, upload
from tests.test_passwords import OTHER, SECRET, rows_of, save, statement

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


def locked(
    client: TestClient, user: User, name: str = "ENBD_Statement_Nov.pdf", password: str = SECRET
) -> uuid.UUID:
    document_id = upload(client, statement(password), name)
    assert status_of(user.id, document_id) == S.PASSWORD_NEEDED
    return document_id


def document_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        document = db.get(Document, document_id)
        assert document is not None
        return document


def password_id(client: TestClient, bank: str) -> str:
    [row] = [p for p in client.get("/passwords").json() if p["bank"] == bank]
    return str(row["id"])


def open_saved(client: TestClient, document_id: uuid.UUID, saved_id: str) -> Any:
    return client.post(f"/documents/{document_id}/password", json={"password_id": saved_id})


def actions_of(user_id: uuid.UUID, document_id: uuid.UUID) -> list[object]:
    with user_session(user_id) as db:
        return [
            (e.details or {}).get("action")
            for e in db.scalars(
                select(DocumentEvent)
                .where(DocumentEvent.document_id == document_id)
                .order_by(DocumentEvent.at, DocumentEvent.id)
            )
        ]


# --- Saving a password in Settings ---


def test_saving_a_password_opens_documents_that_were_waiting_for_it(
    asha: User, asha_client: TestClient
) -> None:
    document_id = locked(asha_client, asha)

    save(asha_client, bank="Emirates NBD", password=SECRET)

    assert status_of(asha.id, document_id) == S.PROCESSED
    assert "password_saved" in actions_of(asha.id, document_id)
    [row] = rows_of(asha.id)
    assert row.last_used_at is not None


def test_replacing_a_password_opens_them_too(asha: User, asha_client: TestClient) -> None:
    save(asha_client, bank="Emirates NBD", password=OTHER)
    document_id = locked(asha_client, asha)
    saved_id = password_id(asha_client, "Emirates NBD")

    response = asha_client.put(f"/passwords/{saved_id}", json={"password": SECRET})

    assert response.status_code == 200, response.text
    assert status_of(asha.id, document_id) == S.PROCESSED


def test_one_that_still_doesnt_open_waits_again_without_using_a_try(
    asha: User, asha_client: TestClient
) -> None:
    document_id = locked(asha_client, asha)
    with user_session(asha.id) as db:
        document = db.get(Document, document_id)
        assert document is not None
        document.password_attempts = 2
        db.commit()

    save(asha_client, bank="FAB", password=OTHER)

    document = document_of(asha.id, document_id)
    assert document.status == S.PASSWORD_NEEDED
    assert document.password_attempts == 2
    assert "password_saved" in actions_of(asha.id, document_id)


def test_only_that_users_documents_are_queued_again(
    asha: User, asha_client: TestClient, ben: User, ben_client: TestClient
) -> None:
    ashas = locked(asha_client, asha)
    bens = locked(ben_client, ben)

    save(asha_client, bank="Emirates NBD", password=SECRET)

    assert status_of(asha.id, ashas) == S.PROCESSED
    assert status_of(ben.id, bens) == S.PASSWORD_NEEDED
    assert "password_saved" not in actions_of(ben.id, bens)


def test_ask_every_time_queues_nothing(asha: User, asha_client: TestClient) -> None:
    document_id = locked(asha_client, asha)

    save(asha_client, bank="Emirates NBD", ask_every_time=True)

    assert status_of(asha.id, document_id) == S.PASSWORD_NEEDED
    assert "password_saved" not in actions_of(asha.id, document_id)


def test_a_document_already_queued_is_never_queued_twice(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id = locked(asha_client, asha)
    started: list[uuid.UUID] = []
    monkeypatch.setattr(
        "app.passwords.requeue.start_pipeline", lambda _user, doc: started.append(doc)
    )

    with user_session(asha.id) as db:
        assert requeue_password_needed(db, asha.id) == [document_id]
    with user_session(asha.id) as db:  # it is `queued` now, so a second save leaves it be
        assert requeue_password_needed(db, asha.id) == []

    assert started == [document_id]
    assert status_of(asha.id, document_id) == S.QUEUED


# --- Opening one with a saved password, by id ---


def saved_before(user_id: uuid.UUID, bank: str, password: str) -> str:
    """A password saved before S-34.5, so saving it didn't queue anything."""
    with user_session(user_id) as db:
        row = DocumentPassword(
            user_id=user_id, bank=bank, encrypted_password=encrypt(password), ask_every_time=False
        )
        db.add(row)
        db.commit()
        return str(row.id)


def test_a_saved_password_opens_it_by_id(asha: User, asha_client: TestClient) -> None:
    document_id = locked(asha_client, asha)
    saved_id = saved_before(asha.id, "Emirates NBD", SECRET)

    response = open_saved(asha_client, document_id, saved_id)

    assert response.status_code == 200, response.text
    assert SECRET not in response.text and "encrypted" not in response.text
    assert response.json()["password"] is None
    assert status_of(asha.id, document_id) == S.PROCESSED
    assert document_of(asha.id, document_id).password_attempts == 0


def test_a_saved_password_that_doesnt_open_it_costs_no_try(
    asha: User, asha_client: TestClient
) -> None:
    save(asha_client, bank="FAB", password=OTHER)
    document_id = locked(asha_client, asha)

    response = open_saved(asha_client, document_id, password_id(asha_client, "FAB"))

    assert response.status_code == 400
    assert response.json()["detail"] == SAVED_DIDNT_OPEN
    assert OTHER not in response.text
    document = document_of(asha.id, document_id)
    assert document.status == S.PASSWORD_NEEDED
    assert document.password_attempts == 0


def test_after_five_wrong_tries_only_replace_is_left_for_saved_passwords_too(
    asha: User, asha_client: TestClient
) -> None:
    save(asha_client, bank="FAB", password=OTHER)
    document_id = locked(asha_client, asha)
    with user_session(asha.id) as db:
        document = db.get(Document, document_id)
        assert document is not None
        document.password_attempts = MAX_ATTEMPTS
        db.commit()

    response = open_saved(asha_client, document_id, password_id(asha_client, "FAB"))

    assert response.status_code == 429


def test_ask_every_time_rows_cant_be_picked(asha: User, asha_client: TestClient) -> None:
    document_id = locked(asha_client, asha)
    save(asha_client, bank="Emirates NBD", ask_every_time=True)

    response = open_saved(asha_client, document_id, password_id(asha_client, "Emirates NBD"))

    assert response.status_code == 400
    assert document_of(asha.id, document_id).password_attempts == 0


def test_another_users_saved_password_cant_be_used(
    asha: User, asha_client: TestClient, ben_client: TestClient
) -> None:
    save(ben_client, bank="FAB", password=OTHER)
    bens_id = password_id(ben_client, "FAB")
    document_id = locked(asha_client, asha)

    assert open_saved(asha_client, document_id, bens_id).status_code == 404
    assert open_saved(ben_client, document_id, bens_id).status_code == 404
    assert document_of(asha.id, document_id).status == S.PASSWORD_NEEDED


def test_exactly_one_of_password_and_password_id(asha: User, asha_client: TestClient) -> None:
    save(asha_client, bank="FAB", password=OTHER)
    document_id = locked(asha_client, asha)
    url = f"/documents/{document_id}/password"
    saved_id = password_id(asha_client, "FAB")

    assert asha_client.post(url, json={}).status_code == 400
    both = asha_client.post(url, json={"password": SECRET, "password_id": saved_id})
    assert both.status_code == 400
    assert SECRET not in both.text
    assert document_of(asha.id, document_id).password_attempts == 0


def test_an_admin_viewing_as_the_user_cant_use_a_saved_password(
    asha: User, asha_client: TestClient, admin_client: TestClient
) -> None:
    save(asha_client, bank="FAB", password=OTHER)
    saved_id = password_id(asha_client, "FAB")
    document_id = locked(asha_client, asha)
    started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert started.status_code == 200, started.text

    assert open_saved(admin_client, document_id, saved_id).status_code == 403
    assert status_of(asha.id, document_id) == S.PASSWORD_NEEDED

"""Where a "password needed" document came from (S-34.2, architecture §8.4, §9.2): the email's
sender, subject and date and the Gmail account, for its owner only; never in admin "view as"."""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.crypto import encrypt
from app.db import user_session
from app.google.oauth import GMAIL_READONLY
from app.models import ConnectedAccount, Document, DocumentStatus, User, UserRole
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import status_of, upload
from tests.test_passwords import statement

SOURCE = {
    "from_name": "HDFC Bank InstaAlerts",
    "from_email": "cc.statements@mail.hdfcbank.com",
    "subject": "Your credit card statement for November",
    "sent_at": "2026-11-12T08:30:00+00:00",
}
GMAIL = "asha.bills@gmail.com"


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


def from_gmail(user: User, client: TestClient, source: dict[str, Any] = SOURCE) -> uuid.UUID:
    """A protected statement stopped at "Password needed", as if imported from Gmail."""
    document_id = upload(client, statement(), "statement.pdf")
    assert status_of(user.id, document_id) == DocumentStatus.PASSWORD_NEEDED
    with user_session(user.id) as db:
        account = ConnectedAccount(
            user_id=user.id,
            provider="google",
            email=GMAIL,
            encrypted_refresh_token=encrypt("x"),
            scopes=GMAIL_READONLY,
            status="connected",
        )
        db.add(account)
        db.flush()
        document = db.get(Document, document_id)
        assert document is not None
        document.source_channel = "gmail"
        document.source_email = source
        document.connected_account_id = account.id
        db.commit()
    return document_id


def test_the_detail_names_the_email_for_the_owner(asha: User, asha_client: TestClient) -> None:
    document_id = from_gmail(asha, asha_client)

    detail = asha_client.get(f"/documents/{document_id}").json()

    assert detail["source_email"] == {**SOURCE, "sent_at": "2026-11-12T08:30:00Z"}
    assert detail["gmail_account"] == GMAIL
    # A sender at a well-known bank suggests it, even before the user has an account there.
    assert detail["password"]["bank"] == "HDFC Bank"


def test_the_list_and_the_batch_name_it_too(asha: User, asha_client: TestClient) -> None:
    document_id = from_gmail(asha, asha_client)

    [item] = asha_client.get("/documents").json()["items"]
    batch_id = item["batch_id"]
    [row] = asha_client.get(f"/batches/{batch_id}").json()["documents"]

    for out in (item, row):
        assert out["id"] == str(document_id)
        assert out["source_email"]["subject"] == SOURCE["subject"]
        assert out["gmail_account"] == GMAIL


def test_an_upload_has_no_source_email(asha: User, asha_client: TestClient) -> None:
    document_id = upload(asha_client, statement(), "statement.pdf")

    detail = asha_client.get(f"/documents/{document_id}").json()

    assert detail["source_email"] is None
    assert detail["gmail_account"] is None
    assert detail["original_filename"] == "statement.pdf"


def test_only_what_is_listed_is_returned(asha: User, asha_client: TestClient) -> None:
    """Whatever else `source_email` holds, the API returns only sender, subject and date."""
    document_id = from_gmail(asha, asha_client, {**SOURCE, "body": "Dear customer, your OTP"})

    detail = asha_client.get(f"/documents/{document_id}").json()

    assert set(detail["source_email"]) == {"from_name", "from_email", "subject", "sent_at"}
    assert "OTP" not in str(detail)


def test_another_user_never_sees_it(asha: User, ben: User, asha_client: TestClient) -> None:
    document_id = from_gmail(asha, asha_client)

    with signed_in(ben.email) as ben_client:
        assert ben_client.get(f"/documents/{document_id}").status_code == 404
        assert ben_client.get("/documents").json()["items"] == []


def test_view_as_never_sees_it(asha: User, admin: User, asha_client: TestClient) -> None:
    document_id = from_gmail(asha, asha_client)

    with signed_in(admin.email) as admin_client:
        started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
        assert started.status_code == 200, started.text
        assert admin_client.get(f"/documents/{document_id}").status_code == 403
        assert admin_client.get("/documents").status_code == 403
        batches = admin_client.get("/batches")
        assert batches.status_code == 403

"""The Android share target, POST /share (S-16.4)."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.main import app
from app.models import Batch, Document, User
from tests.helpers import make_user, signed_in
from tests.test_documents import files, jpeg, pdf


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db, email="asha@example.com", name="Asha")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


def share(client: TestClient, *items: tuple[str, bytes], **form: str) -> Response:
    return client.post("/share", files=files(*items), data=form, follow_redirects=False)


def documents_of(user_id: uuid.UUID) -> list[Document]:
    with user_session(user_id) as session:
        return list(session.scalars(select(Document).order_by(Document.created_at)))


def test_sharing_a_pdf_creates_a_document_and_opens_upload(
    asha: User, asha_client: TestClient
) -> None:
    # Android also sends the share's title and text; they are ignored.
    response = share(asha_client, ("bill.pdf", pdf()), title="Bill", text="From WhatsApp")
    assert response.status_code == 303
    assert response.headers["location"] == "/upload?shared=1&rejected=0"
    (document,) = documents_of(asha.id)
    assert document.source_channel == "share"
    assert document.original_filename == "bill.pdf"
    with user_session(asha.id) as session:
        assert session.scalars(select(Batch.source_channel)).all() == ["share"]


def test_several_files_go_into_one_batch(asha: User, asha_client: TestClient) -> None:
    response = share(asha_client, ("a.jpg", jpeg()), ("b.png", jpeg()), ("c.txt", b"hello"))
    assert response.headers["location"] == "/upload?shared=2&rejected=1"
    docs = documents_of(asha.id)
    assert len(docs) == 2
    assert len({d.batch_id for d in docs}) == 1


def test_nothing_usable_says_so(asha: User, asha_client: TestClient) -> None:
    response = share(asha_client, ("notes.txt", b"hello"))
    assert response.headers["location"] == "/upload?shared=0&rejected=1"
    assert documents_of(asha.id) == []


def test_no_files_at_all(asha: User, asha_client: TestClient) -> None:
    response = asha_client.post("/share", data={"text": "hi"}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/upload?shared=failed"
    assert documents_of(asha.id) == []


def test_signed_out_goes_to_sign_in(asha: User) -> None:
    with TestClient(app) as client:
        response = share(client, ("bill.pdf", pdf()))
    assert response.status_code == 303
    assert response.headers["location"] == "/sign-in?next=%2Fupload"
    assert documents_of(asha.id) == []

"""Admin list and retry of failed documents, without document details (S-5.1, §13).

The 403 for users and 401 when signed out are covered with every admin endpoint in test_admin.py.
"""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from app.models import AuditLog, Document, DocumentStatus, User, UserRole
from app.pipeline import tasks
from app.pipeline.tasks import Stage
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import Listener, make_document, path_of, status_of, upload


@pytest.fixture
def admin(db: Session) -> User:
    return make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def admin_client(admin: User) -> Iterator[TestClient]:
    with signed_in(admin.email) as c:
        yield c


@pytest.fixture
def failed_document(asha: User, monkeypatch: pytest.MonkeyPatch) -> uuid.UUID:
    """One of Asha's uploads that failed at the quality stage."""

    def broken(db: Session, stage: Stage, document: Document) -> None:
        if stage.name == "quality":
            raise RuntimeError("boom")

    with monkeypatch.context() as patch:
        patch.setitem(tasks.STAGE_WORK, "quality", broken)
        with signed_in(asha.email) as client:
            document_id = upload(client, name="HDFC statement March.jpg")
    assert status_of(asha.id, document_id) == DocumentStatus.FAILED
    return document_id


def test_the_list_shows_who_where_and_why_but_nothing_about_the_document(
    admin_client: TestClient, asha: User, failed_document: uuid.UUID
) -> None:
    response = admin_client.get("/admin/failed-documents")
    assert response.status_code == 200
    [item] = response.json()
    assert set(item) == {"document_id", "user_id", "user_name", "stage", "error", "failed_at"}
    assert item["document_id"] == str(failed_document)
    assert (item["user_id"], item["user_name"]) == (str(asha.id), "Asha")
    assert (item["stage"], item["error"]) == ("quality", "RuntimeError")
    assert "statement" not in response.text
    assert "image/jpeg" not in response.text


def test_only_failed_documents_are_listed(admin_client: TestClient, asha: User) -> None:
    for status in (DocumentStatus.QUEUED, DocumentStatus.PROCESSED, DocumentStatus.NEEDS_REVIEW):
        make_document(asha.id, status)
    assert admin_client.get("/admin/failed-documents").json() == []


def test_retry_runs_the_pipeline_again_and_is_audited(
    admin_client: TestClient, admin: User, asha: User, failed_document: uuid.UUID, db: Session
) -> None:
    listener = Listener(asha.id)
    try:
        response = admin_client.post(f"/admin/failed-documents/{failed_document}/retry")
        messages = listener.messages()
    finally:
        listener.close()
    assert response.status_code == 204
    assert status_of(asha.id, failed_document) == DocumentStatus.PROCESSED
    path = path_of(asha.id, failed_document)
    assert path[path.index(("failed", "queued")) :][-1] == ("validating", "processed")
    assert (messages[0]["from_status"], messages[0]["to_status"]) == ("failed", "queued")
    assert admin_client.get("/admin/failed-documents").json() == []

    [entry] = db.scalars(select(AuditLog)).all()
    assert (entry.action, entry.actor_id, entry.target_user_id) == (
        "document.retry",
        admin.id,
        asha.id,
    )
    assert entry.details == {"document_id": str(failed_document)}


def test_retry_of_a_document_that_isnt_failed_is_404(
    admin_client: TestClient, asha: User, db: Session
) -> None:
    processed = make_document(asha.id, DocumentStatus.PROCESSED)
    for document_id in (processed.id, uuid.uuid4()):
        response = admin_client.post(f"/admin/failed-documents/{document_id}/retry")
        assert response.status_code == 404
        assert response.json() == {"detail": "No failed document with this ID."}
    assert status_of(asha.id, processed.id) == DocumentStatus.PROCESSED
    assert db.scalars(select(AuditLog)).all() == []


@pytest.mark.parametrize(
    "function", ["admin_failed_documents()", "admin_requeue_failed_document(uuid)"]
)
@pytest.mark.parametrize(("role", "allowed"), [("app_user", True), ("app_admin", False)])
def test_only_app_user_may_call_the_functions(
    owner_engine: Engine, function: str, role: str, allowed: bool
) -> None:
    with owner_engine.connect() as conn:
        granted = conn.scalar(
            text("SELECT has_function_privilege(:role, :fn, 'EXECUTE')"),
            {"role": role, "fn": function},
        )
    assert granted is allowed

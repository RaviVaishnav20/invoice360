"""Batches: counts by status, detail, retry failed, delete, and isolation (S-14.3)."""

import uuid
from collections.abc import Iterator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents import batches, service
from app.documents.states import transition
from app.models import Document, DocumentStatus, Invoice, User
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import Listener, events_of, status_of
from tests.test_documents import count, files, jpeg, pdf, post, stored_files

S = DocumentStatus


@pytest.fixture(autouse=True)
def no_pipeline(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    """Documents stay where the test puts them. Returns the IDs a retry would have queued."""
    monkeypatch.setattr(service, "start_pipeline", lambda _user, _doc: None)
    started: list[uuid.UUID] = []
    monkeypatch.setattr(batches, "start_pipeline", lambda _user, doc: started.append(doc))
    return started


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


def upload_batch(client: TestClient, n: int) -> tuple[uuid.UUID, list[uuid.UUID]]:
    body = post(client, files(*[(f"bill-{i}.jpg", jpeg()) for i in range(n)])).json()
    return uuid.UUID(body["batch_id"]), [uuid.UUID(r["document_id"]) for r in body["results"]]


Step = tuple[S, dict[str, str] | None]


def move(user_id: uuid.UUID, document_id: uuid.UUID, *path: Step) -> None:
    with user_session(user_id) as db:
        document = db.get(Document, document_id)
        assert document is not None
        for to_status, details in path:
            transition(db, document, to_status, details)
        db.commit()


def fail(user_id: uuid.UUID, document_id: uuid.UUID, stage: str = "preprocess") -> None:
    move(user_id, document_id, (S.PREPROCESSING, None), (S.FAILED, {"stage": stage, "error": "X"}))


def add_invoice(user_id: uuid.UUID, document_id: uuid.UUID) -> None:
    with user_session(user_id) as db:
        db.add(Invoice(user_id=user_id, document_id=document_id, grand_total=Decimal("10.00")))
        db.commit()


# --- List ---


def test_the_list_counts_documents_by_status(asha: User, asha_client: TestClient) -> None:
    batch_id, docs = upload_batch(asha_client, 4)
    fail(asha.id, docs[0])
    move(asha.id, docs[1], (S.PREPROCESSING, None))

    body = asha_client.get("/batches").json()
    assert body["total"] == 1
    [item] = body["items"]
    assert item["id"] == str(batch_id)
    assert item["source_channel"] == "upload"
    assert item["total"] == 4
    assert item["counts"] == {"queued": 2, "preprocessing": 1, "failed": 1}


def test_the_list_is_newest_first_and_pages(asha_client: TestClient) -> None:
    first, _ = upload_batch(asha_client, 1)
    second, _ = upload_batch(asha_client, 2)
    body = asha_client.get("/batches").json()
    assert [i["id"] for i in body["items"]] == [str(second), str(first)]

    page = asha_client.get("/batches?limit=1&offset=1").json()
    assert page["total"] == 2
    assert [i["id"] for i in page["items"]] == [str(first)]


def test_a_batch_with_no_documents_left_is_not_listed(asha_client: TestClient) -> None:
    _, [doc] = upload_batch(asha_client, 1)
    assert asha_client.delete(f"/documents/{doc}").status_code == 204
    assert asha_client.get("/batches").json() == {
        "items": [],
        "total": 0,
        "limit": 20,
        "offset": 0,
    }


def test_duplicates_count_in_their_batch(asha_client: TestClient) -> None:
    data = jpeg()
    post(asha_client, files(("a.jpg", data)))
    body = post(asha_client, files(("b.jpg", data), ("c.pdf", pdf()))).json()
    items = asha_client.get("/batches").json()["items"]
    item = next(i for i in items if i["id"] == body["batch_id"])
    assert item["counts"] == {"duplicate": 1, "queued": 1}


# --- Detail ---


def test_the_detail_lists_documents_with_their_reasons(asha: User, asha_client: TestClient) -> None:
    batch_id, docs = upload_batch(asha_client, 3)
    fail(asha.id, docs[0], stage="extract")
    with user_session(asha.id) as db:
        document = db.get(Document, docs[1])
        assert document is not None
        document.rejection_reason = "Not a bill: a photo of a cat."
        transition(db, document, S.PREPROCESSING)
        transition(db, document, S.QUALITY)
        transition(db, document, S.TRIAGE)
        transition(db, document, S.NOT_A_BILL)
        db.commit()
    add_invoice(asha.id, docs[2])

    body = asha_client.get(f"/batches/{batch_id}").json()
    assert body["total"] == 3
    assert body["counts"] == {"failed": 1, "not_a_bill": 1, "queued": 1}
    assert body["invoice_count"] == 1
    by_id = {d["id"]: d for d in body["documents"]}
    assert by_id[str(docs[0])]["status"] == "failed"
    assert by_id[str(docs[0])]["failed_stage"] == "extract"
    assert by_id[str(docs[1])]["rejection_reason"] == "Not a bill: a photo of a cat."
    assert by_id[str(docs[1])]["failed_stage"] is None
    assert by_id[str(docs[2])]["has_file"] is True


def test_an_unknown_batch_is_404(asha_client: TestClient) -> None:
    missing = uuid.uuid4()
    assert asha_client.get(f"/batches/{missing}").status_code == 404
    assert asha_client.post(f"/batches/{missing}/retry").status_code == 404
    assert asha_client.delete(f"/batches/{missing}").status_code == 404


# --- Retry ---


def test_retry_queues_only_the_failed_documents(
    asha: User, asha_client: TestClient, no_pipeline: list[uuid.UUID]
) -> None:
    batch_id, docs = upload_batch(asha_client, 3)
    fail(asha.id, docs[0])
    fail(asha.id, docs[1])
    move(asha.id, docs[2], (S.PREPROCESSING, None))

    response = asha_client.post(f"/batches/{batch_id}/retry")
    assert response.status_code == 200
    assert response.json() == {"retried": 2}
    assert [status_of(asha.id, d) for d in docs] == ["queued", "queued", "preprocessing"]
    assert sorted(no_pipeline) == sorted(docs[:2])
    last = events_of(asha.id, docs[0])[-1]
    assert (last.from_status, last.to_status, last.details) == (
        "failed",
        "queued",
        {"action": "retry"},
    )

    # Nothing left to retry.
    assert asha_client.post(f"/batches/{batch_id}/retry").json() == {"retried": 0}


def test_retry_publishes_the_changes_with_their_batch(asha: User, asha_client: TestClient) -> None:
    batch_id, [doc] = upload_batch(asha_client, 1)
    fail(asha.id, doc)
    listener = Listener(asha.id)
    try:
        asha_client.post(f"/batches/{batch_id}/retry")
        [message] = listener.messages()
    finally:
        listener.close()
    assert message["document_id"] == str(doc)
    assert message["batch_id"] == str(batch_id)
    assert (message["from_status"], message["to_status"]) == ("failed", "queued")


# --- Delete ---


def test_delete_removes_the_batch_its_documents_invoices_and_files(
    asha: User, asha_client: TestClient, owner_engine: Engine
) -> None:
    batch_id, docs = upload_batch(asha_client, 2)
    keep_batch, [keep] = upload_batch(asha_client, 1)
    add_invoice(asha.id, docs[0])

    assert asha_client.delete(f"/batches/{batch_id}").status_code == 204
    assert asha_client.get(f"/batches/{batch_id}").status_code == 404
    assert asha_client.delete(f"/batches/{batch_id}").status_code == 404
    assert count(owner_engine, "batches") == 1
    assert count(owner_engine, "documents") == 1
    assert count(owner_engine, "invoices") == 0
    assert count(owner_engine, "document_events") == 1
    assert stored_files() == {f"{asha.id}/{keep}/original.jpg"}
    assert [i["id"] for i in asha_client.get("/batches").json()["items"]] == [str(keep_batch)]


# --- Isolation ---


def test_another_users_batch_is_invisible_and_untouchable(
    asha: User, asha_client: TestClient, ben_client: TestClient, owner_engine: Engine
) -> None:
    batch_id, [doc] = upload_batch(asha_client, 1)
    fail(asha.id, doc)

    assert ben_client.get("/batches").json()["items"] == []
    assert ben_client.get(f"/batches/{batch_id}").status_code == 404
    assert ben_client.post(f"/batches/{batch_id}/retry").status_code == 404
    assert ben_client.delete(f"/batches/{batch_id}").status_code == 404
    assert status_of(asha.id, doc) == "failed"
    assert count(owner_engine, "documents") == 1


def test_signed_out_gets_401(clean_state: None) -> None:
    from app.main import app

    with TestClient(app) as client:
        assert client.get("/batches").status_code == 401

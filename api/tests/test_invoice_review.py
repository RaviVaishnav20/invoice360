"""The review queue (S-8.3): approve as is, and an admin's "reprocess with…".

Invoices are saved from recorded extraction fixtures; no test calls an AI service.
"""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db import user_session
from app.models import Document, DocumentStatus, Invoice, User, UserRole
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    events_of,
    extract_fixture,
    fake_extract,
    receipt,
    status_of,
    upload,
)
from tests.test_invoice_edit import saved, wrong_total

S = DocumentStatus


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def rafi(db: Session) -> User:
    return make_user(db, email="rafi@example.com", name="Rafi", role=UserRole.ADMIN)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


@pytest.fixture
def rafi_client(rafi: User) -> Iterator[TestClient]:
    with signed_in(rafi.email) as c:
        yield c


def document_of(user_id: uuid.UUID, invoice_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        invoice = db.get(Invoice, invoice_id)
        assert invoice is not None
        document = db.get(Document, invoice.document_id)
        assert document is not None
        db.expunge(document)
        return document


def uploaded_for_review(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> str:
    """An upload run through the pipeline (fixtures, no AI) that lands in review."""
    fake_extract(monkeypatch, wrong_total())
    upload(client, receipt())
    [invoice_id] = queue(client)
    return invoice_id


def queue(client: TestClient) -> list[str]:
    response = client.get("/invoices", params={"status": "needs_review"})
    assert response.status_code == 200, response.text
    return [row["id"] for row in response.json()["items"]]


# --- Approve as is ---


def test_approving_keeps_the_values_and_leaves_the_queue(
    asha: User, asha_client: TestClient
) -> None:
    invoice_id = saved(asha.id, wrong_total())
    assert queue(asha_client) == [str(invoice_id)]

    response = asha_client.post(f"/invoices/{invoice_id}/approve")
    assert response.status_code == 200, response.text
    after = response.json()

    assert after["status"] == S.PROCESSED
    assert after["review_status"] == "reviewed"
    assert after["reviewed_at"] is not None
    assert after["grand_total"] == "31.00"  # unchanged
    assert list(after["validation"]["fields"]) == ["grand_total"]  # what was accepted
    assert after["corrections_count"] == 0
    document_id = uuid.UUID(after["document_id"])
    last = events_of(asha.id, document_id)[-1]
    assert (last.from_status, last.to_status) == (S.NEEDS_REVIEW, S.PROCESSED)
    assert last.details == {"stage": "review", "action": "approve"}
    assert queue(asha_client) == []
    assert asha_client.get("/invoices").json()["needs_review_count"] == 0


def test_approving_an_invoice_not_in_review_is_refused(asha: User, asha_client: TestClient) -> None:
    invoice_id = saved(asha.id, extract_fixture("grocery_ae"))
    response = asha_client.post(f"/invoices/{invoice_id}/approve")
    assert response.status_code == 409
    assert response.json()["detail"] == "This invoice isn't waiting for review."


def test_approving_an_unknown_invoice_is_not_found(asha_client: TestClient) -> None:
    assert asha_client.post(f"/invoices/{uuid.uuid4()}/approve").status_code == 404


# --- Reprocess with… ---


def test_an_admin_reprocesses_with_the_chosen_provider(
    rafi: User, rafi_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    invoice_id = uploaded_for_review(rafi_client, monkeypatch)
    document_id = document_of(rafi.id, uuid.UUID(invoice_id)).id
    router = fake_extract(monkeypatch, "grocery_ae")  # the new reading adds up

    response = rafi_client.post(f"/invoices/{invoice_id}/reprocess", json={"provider": "gpt"})
    assert response.status_code == 202, response.text

    assert router.overrides == ["gpt"]
    assert status_of(rafi.id, document_id) == S.PROCESSED
    document = document_of(rafi.id, uuid.UUID(invoice_id))
    assert document.llm_override is None  # used once
    detail = rafi_client.get(f"/invoices/{invoice_id}").json()
    assert detail["id"] == invoice_id  # the same invoice, updated
    assert detail["grand_total"] == "21.00"
    assert detail["review_status"] == "unreviewed"
    path = [(e.from_status, e.to_status) for e in events_of(rafi.id, document_id)]
    assert path[-4:] == [
        (S.NEEDS_REVIEW, S.TRIAGE),
        (S.TRIAGE, S.EXTRACTING),
        (S.EXTRACTING, S.VALIDATING),
        (S.VALIDATING, S.PROCESSED),
    ]
    reprocessed = events_of(rafi.id, document_id)[-4]
    assert reprocessed.details == {"action": "reprocess", "stage": "extract", "provider": "gpt"}


def test_a_reprocess_that_still_fails_comes_back_to_the_queue(
    rafi: User, rafi_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    invoice_id = uploaded_for_review(rafi_client, monkeypatch)
    response = rafi_client.post(f"/invoices/{invoice_id}/reprocess", json={"provider": "claude"})
    assert response.status_code == 202
    assert queue(rafi_client) == [invoice_id]


def test_only_admins_can_reprocess(asha: User, asha_client: TestClient) -> None:
    invoice_id = saved(asha.id, wrong_total())
    response = asha_client.post(f"/invoices/{invoice_id}/reprocess", json={"provider": "gpt"})
    assert response.status_code == 403
    assert status_of(asha.id, document_of(asha.id, invoice_id).id) == S.NEEDS_REVIEW


def test_reprocess_needs_a_known_provider_and_an_invoice_in_review(
    rafi: User, rafi_client: TestClient
) -> None:
    in_review = saved(rafi.id, wrong_total())
    bad = rafi_client.post(f"/invoices/{in_review}/reprocess", json={"provider": "gemini"})
    assert bad.status_code == 422
    done = saved(rafi.id, extract_fixture("grocery_ae"))
    assert (
        rafi_client.post(f"/invoices/{done}/reprocess", json={"provider": "gpt"}).status_code == 409
    )


# --- Isolation ---


def test_no_one_can_approve_or_reprocess_another_users_invoice(
    asha: User, rafi: User, rafi_client: TestClient
) -> None:
    invoice_id = saved(asha.id, wrong_total())
    assert rafi_client.post(f"/invoices/{invoice_id}/approve").status_code == 404
    response = rafi_client.post(f"/invoices/{invoice_id}/reprocess", json={"provider": "gpt"})
    assert response.status_code == 404
    document = document_of(asha.id, invoice_id)
    assert document.status == S.NEEDS_REVIEW
    assert document.llm_override is None


def test_an_unknown_override_is_dropped_and_ignored() -> None:
    from app.config import Stage
    from app.pipeline.extract import take_override

    document = Document(llm_override={"extract": "gemini", "triage": "gpt"})
    assert take_override(document, Stage.EXTRACT) is None
    assert document.llm_override == {"triage": "gpt"}
    assert take_override(Document(llm_override=None), Stage.EXTRACT) is None

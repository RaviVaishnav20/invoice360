"""The validate stage: results stored per field, and needs_review on any failure (S-7.4).

Answers come from recorded fixtures in `fixtures/extract/`; no test calls an AI service.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.models import Document, DocumentStatus, Invoice, User
from app.pipeline.save import save_invoice
from app.pipeline.tasks import STAGES, run_stage
from app.pipeline.validate import validate_document
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    events_of,
    extract_fixture,
    fake_extract,
    fake_triage,
    make_document,
    receipt,
    status_of,
    triage_fixture,
    upload,
)

S = DocumentStatus


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def ae_triage(category: str = "grocery") -> dict[str, Any]:
    return {**triage_fixture("amazon_invoice"), "category": category, "country": "AE"}


def invoice_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Invoice:
    with user_session(user_id) as db:
        return db.scalars(select(Invoice).where(Invoice.document_id == document_id)).one()


@pytest.mark.parametrize(
    ("fixture", "category"),
    [("grocery_ae", "grocery"), ("amazon_ae", "ecommerce"), ("restaurant_ae", "restaurant")],
)
def test_correct_samples_pass_and_are_processed(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,
    asha_client: TestClient,
    fixture: str,
    category: str,
) -> None:
    fake_triage(monkeypatch, ae_triage(category))
    fake_extract(monkeypatch, fixture)
    document_id = upload(asha_client, receipt())

    assert status_of(asha.id, document_id) == S.PROCESSED
    validation = invoice_of(asha.id, document_id).validation
    assert validation is not None
    assert validation["passed"] is True
    assert validation["fields"] == {}
    assert validation["checks"]["totals"] == "pass"


def test_a_wrong_total_is_flagged_and_needs_review(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, ae_triage())
    fake_extract(monkeypatch, {**extract_fixture("grocery_ae"), "grand_total": "31.00"})
    document_id = upload(asha_client, receipt())

    assert status_of(asha.id, document_id) == S.NEEDS_REVIEW
    validation = invoice_of(asha.id, document_id).validation
    assert validation is not None
    assert validation["passed"] is False
    assert list(validation["fields"]) == ["grand_total"]
    assert validation["fields"]["grand_total"][0]["check"] == "totals"

    last = events_of(asha.id, document_id)[-1]
    assert (last.from_status, last.to_status) == (S.VALIDATING, S.NEEDS_REVIEW)
    # Field paths only: no amounts in the event.
    assert last.details == {"stage": "validate", "fields": ["grand_total"]}


def validating(user_id: uuid.UUID, data: dict[str, Any]) -> uuid.UUID:
    """A document waiting in `validating`, with its invoice saved from `data`."""
    document = make_document(user_id, S.VALIDATING)
    with user_session(user_id) as db:
        row = db.get(Document, document.id)
        assert row is not None
        row.triage = ae_triage()
        row.extraction = {"data": data, "schema": {"category": "grocery"}, "provisional": True}
        db.flush()
        save_invoice(db, row)
        db.commit()
    return document.id


def test_running_validate_again_overwrites_the_result(asha: User) -> None:
    document_id = validating(asha.id, extract_fixture("grocery_ae"))
    with user_session(asha.id) as db:
        document = db.get(Document, document_id)
        assert document is not None
        validate_document(db, document)
        db.flush()
        first = invoice_of_in(db, document_id).validation
        validate_document(db, document)
        db.commit()
    assert invoice_of(asha.id, document_id).validation == first
    assert status_of(asha.id, document_id) == S.VALIDATING  # passed: the stage moves it on


def test_a_redelivered_message_after_processing_does_nothing(asha: User) -> None:
    document_id = validating(asha.id, extract_fixture("grocery_ae"))
    assert run_stage(STAGES["validate"], str(asha.id), str(document_id)) is True
    assert status_of(asha.id, document_id) == S.PROCESSED
    first = invoice_of(asha.id, document_id).validation
    assert run_stage(STAGES["validate"], str(asha.id), str(document_id)) is False
    assert invoice_of(asha.id, document_id).validation == first


def test_a_document_without_an_invoice_fails(asha: User) -> None:
    document = make_document(asha.id, S.VALIDATING)
    with user_session(asha.id) as db:
        row = db.get(Document, document.id)
        assert row is not None
        with pytest.raises(LookupError):
            validate_document(db, row)


def invoice_of_in(db: Session, document_id: uuid.UUID) -> Invoice:
    return db.scalars(select(Invoice).where(Invoice.document_id == document_id)).one()

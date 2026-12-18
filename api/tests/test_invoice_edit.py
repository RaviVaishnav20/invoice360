"""Invoice detail and editing (S-8.2): corrections recorded, validators run again, status follows.

Invoices are saved from recorded extraction fixtures; no test calls an AI service.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents.states import transition
from app.invoices.editing import HEADER_FIELDS, LINE_FIELDS
from app.models import Correction, Document, DocumentStatus, Invoice, LineItem, User
from app.pipeline.save import save_invoice
from app.pipeline.validate import validate_document
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    events_of,
    extract_fixture,
    make_document,
    status_of,
    triage_fixture,
)

S = DocumentStatus


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def saved(user_id: uuid.UUID, data: dict[str, Any]) -> uuid.UUID:
    """A document run through save and validate, as the pipeline leaves it; returns the invoice."""
    document = make_document(user_id, S.VALIDATING)
    with user_session(user_id) as db:
        row = db.get(Document, document.id)
        assert row is not None
        row.triage = {**triage_fixture("amazon_invoice"), "category": "grocery", "country": "AE"}
        row.extraction = {"data": data, "schema": {"category": "grocery"}, "provisional": True}
        db.flush()
        save_invoice(db, row)
        validate_document(db, row)
        if row.status == S.VALIDATING:
            transition(db, row, S.PROCESSED)
        invoice_id = db.scalars(select(Invoice.id).where(Invoice.document_id == row.id)).one()
        db.commit()
    return invoice_id


def wrong_total() -> dict[str, Any]:
    return {**extract_fixture("grocery_ae"), "grand_total": "31.00"}


def form(detail: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """The detail page's form for `detail`, with `changes` applied."""
    body = {key: detail[key] for key in ("merchant", *HEADER_FIELDS)}
    body["line_items"] = [
        {key: line[key] for key in ("id", *LINE_FIELDS)} for line in detail["line_items"]
    ]
    body.update(changes)
    return body


def corrections(user_id: uuid.UUID, invoice_id: uuid.UUID) -> list[tuple[str, Any, Any]]:
    with user_session(user_id) as db:
        rows = db.scalars(
            select(Correction).where(Correction.invoice_id == invoice_id).order_by(Correction.at)
        )
        return sorted((r.field_path, r.old_value, r.new_value) for r in rows)


def test_detail_shows_fields_lines_and_problems(asha: User, asha_client: TestClient) -> None:
    invoice_id = saved(asha.id, wrong_total())
    response = asha_client.get(f"/invoices/{invoice_id}")
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["status"] == S.NEEDS_REVIEW
    assert detail["review_status"] == "unreviewed"
    assert detail["merchant"] == "Example Mart"
    assert detail["grand_total"] == "31.00"
    assert [line["description"] for line in detail["line_items"]] == ["BANANA", "MILK 1L"]
    assert list(detail["validation"]["fields"]) == ["grand_total"]
    assert detail["extras"]["category"] == "grocery"
    assert detail["corrections_count"] == 0


def test_fixing_a_wrong_total_records_a_correction_and_clears_the_warning(
    asha: User, asha_client: TestClient
) -> None:
    invoice_id = saved(asha.id, wrong_total())
    detail = asha_client.get(f"/invoices/{invoice_id}").json()
    document_id = uuid.UUID(detail["document_id"])

    response = asha_client.put(f"/invoices/{invoice_id}", json=form(detail, grand_total="21.00"))
    assert response.status_code == 200, response.text
    after = response.json()

    assert corrections(asha.id, invoice_id) == [("grand_total", "31.00", "21.00")]
    assert after["validation"]["passed"] is True
    assert after["validation"]["checks"]["totals"] == "pass"
    assert after["validation"]["fields"] == {}
    assert after["status"] == S.PROCESSED
    assert after["review_status"] == "reviewed"
    assert after["reviewed_at"] is not None
    assert after["corrections_count"] == 1
    assert status_of(asha.id, document_id) == S.PROCESSED
    last = events_of(asha.id, document_id)[-1]
    assert (last.from_status, last.to_status) == (S.NEEDS_REVIEW, S.PROCESSED)
    assert last.details == {"stage": "review", "fields": []}


def test_an_edit_that_leaves_a_failure_stays_in_review(asha: User, asha_client: TestClient) -> None:
    invoice_id = saved(asha.id, wrong_total())
    detail = asha_client.get(f"/invoices/{invoice_id}").json()

    after = asha_client.put(f"/invoices/{invoice_id}", json=form(detail, invoice_no="1043")).json()

    assert corrections(asha.id, invoice_id) == [("invoice_no", "1042", "1043")]
    assert after["status"] == S.NEEDS_REVIEW
    assert after["review_status"] == "reviewed"
    assert list(after["validation"]["fields"]) == ["grand_total"]


def test_breaking_a_processed_invoice_moves_it_to_review(
    asha: User, asha_client: TestClient
) -> None:
    invoice_id = saved(asha.id, extract_fixture("grocery_ae"))
    detail = asha_client.get(f"/invoices/{invoice_id}").json()
    assert detail["status"] == S.PROCESSED

    after = asha_client.put(f"/invoices/{invoice_id}", json=form(detail, grand_total="50")).json()

    assert after["status"] == S.NEEDS_REVIEW
    last = events_of(asha.id, uuid.UUID(detail["document_id"]))[-1]
    assert (last.from_status, last.to_status) == (S.PROCESSED, S.NEEDS_REVIEW)
    assert last.details == {"stage": "review", "fields": ["grand_total"]}


def test_saving_the_same_form_again_writes_no_corrections(
    asha: User, asha_client: TestClient
) -> None:
    invoice_id = saved(asha.id, wrong_total())
    detail = asha_client.get(f"/invoices/{invoice_id}").json()
    body = form(detail, grand_total="21.00")
    asha_client.put(f"/invoices/{invoice_id}", json=body)
    again = asha_client.put(f"/invoices/{invoice_id}", json=body)
    assert again.status_code == 200
    assert len(corrections(asha.id, invoice_id)) == 1
    # Unchanged values sent in another form ("21" for "21.00") aren't corrections either.
    asha_client.put(f"/invoices/{invoice_id}", json={**body, "grand_total": "21"})
    assert len(corrections(asha.id, invoice_id)) == 1


def test_line_edits_adds_and_deletes(asha: User, asha_client: TestClient) -> None:
    invoice_id = saved(asha.id, extract_fixture("grocery_ae"))
    detail = asha_client.get(f"/invoices/{invoice_id}").json()
    _banana, milk = form(detail)["line_items"]
    bread = {
        "description": "BREAD",
        "qty": "1",
        "unit": None,
        "unit_price": "4.00",
        "line_total": "4.00",
        "tax_rate": "5.00",
        "tax_amount": "0.20",
        "hsn_code": None,
    }
    # Banana deleted; milk's quantity fixed; bread added after it.
    body = form(detail, line_items=[{**milk, "qty": "3"}, bread])
    response = asha_client.put(f"/invoices/{invoice_id}", json=body)
    assert response.status_code == 200, response.text
    lines = response.json()["line_items"]

    assert [(line["line_no"], line["description"]) for line in lines] == [
        (1, "MILK 1L"),
        (2, "BREAD"),
    ]
    assert lines[0]["id"] == milk["id"]
    recorded = corrections(asha.id, invoice_id)
    assert [path for path, _, _ in recorded] == ["line_items/0", "line_items/1", "line_items/1/qty"]
    deleted = recorded[0]
    assert deleted[1]["description"] == "BANANA" and deleted[2] is None
    added = recorded[1]
    assert added[1] is None and added[2]["description"] == "BREAD"
    assert recorded[2][1:] == ("2.0000", "3")
    # The milk line keeps its category fields.
    with user_session(asha.id) as db:
        line = db.get(LineItem, uuid.UUID(milk["id"]))
        assert line is not None
        assert line.extras.get("category_fields", {}).get("weighed") is False


def test_merchant_rename_finds_or_creates_the_merchant(asha: User, asha_client: TestClient) -> None:
    invoice_id = saved(asha.id, extract_fixture("grocery_ae"))
    detail = asha_client.get(f"/invoices/{invoice_id}").json()
    body = form(detail, merchant="Other Mart")
    after = asha_client.put(f"/invoices/{invoice_id}", json=body).json()
    assert after["merchant"] == "Other Mart"
    assert corrections(asha.id, invoice_id) == [("merchant", "Example Mart", "Other Mart")]


@pytest.mark.parametrize(
    "change",
    [
        {"currency": "DOLLARS"},
        {"grand_total": "abc"},
        {"grand_total": "1.234"},
        {"card_last4": "12"},
        {"line_items": [{"description": ""}]},
        {"line_items": [{"id": str(uuid.uuid4()), "description": "X"}]},
    ],
)
def test_bad_values_are_refused(
    asha: User, asha_client: TestClient, change: dict[str, Any]
) -> None:
    invoice_id = saved(asha.id, wrong_total())
    detail = asha_client.get(f"/invoices/{invoice_id}").json()
    response = asha_client.put(f"/invoices/{invoice_id}", json=form(detail, **change))
    assert response.status_code == 422
    assert corrections(asha.id, invoice_id) == []
    assert status_of(asha.id, uuid.UUID(detail["document_id"])) == S.NEEDS_REVIEW


def test_an_invoice_being_processed_cant_be_edited(asha: User, asha_client: TestClient) -> None:
    invoice_id = saved(asha.id, wrong_total())
    detail = asha_client.get(f"/invoices/{invoice_id}").json()
    with user_session(asha.id) as db:
        document = db.get(Document, uuid.UUID(detail["document_id"]))
        assert document is not None
        document.status = S.EXTRACTING
        db.commit()
    response = asha_client.put(f"/invoices/{invoice_id}", json=form(detail, grand_total="21"))
    assert response.status_code == 409
    assert corrections(asha.id, invoice_id) == []


def test_another_users_invoice_is_not_found(asha: User, ben: User, asha_client: TestClient) -> None:
    invoice_id = saved(asha.id, wrong_total())
    detail = asha_client.get(f"/invoices/{invoice_id}").json()
    with signed_in(ben.email) as ben_client:
        assert ben_client.get(f"/invoices/{invoice_id}").status_code == 404
        response = ben_client.put(f"/invoices/{invoice_id}", json=form(detail, grand_total="21"))
        assert response.status_code == 404
    assert corrections(asha.id, invoice_id) == []


def test_signed_out_is_refused() -> None:
    from app.main import app

    with TestClient(app) as client:
        assert client.get(f"/invoices/{uuid.uuid4()}").status_code == 401

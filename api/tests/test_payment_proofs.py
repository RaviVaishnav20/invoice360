"""Payment confirmations (S-18.2): a payment proof linked to the invoice it paid counts once.

The pipeline runs inline; triage and extraction answer from recorded fixtures, never an AI service.
The near-duplicate check is on here, to show it leaves a proof and its invoice alone.
"""

import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.documents.payments import link_payments, similar_merchants
from app.models import Document, DocumentStatus, Invoice, Merchant, User
from app.pipeline import tasks
from app.pipeline.extract import load_prompt
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    events_of,
    extract_fixture,
    fake_extract,
    fake_triage,
    receipt,
    triage_fixture,
    upload,
)

S = DocumentStatus


@pytest.fixture(autouse=True)
def check_duplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "CHECK_DUPLICATES", True)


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


_SIZE = iter(range(10_000))


def screenshot(client: TestClient) -> uuid.UUID:
    """A PNG screen capture, different each time."""
    return upload(client, receipt(size=(700 + next(_SIZE), 1400), fmt="PNG"), name="pay.png")


def photo(client: TestClient) -> uuid.UUID:
    """A phone photo of a paper bill, different each time."""
    return upload(client, receipt(size=(800 + next(_SIZE), 1100)), name="photo.jpg")


_BASE_TRIAGE = triage_fixture("amazon_invoice")
BILL_TRIAGE = {
    **_BASE_TRIAGE,
    "platform": None,
    "source_kind": "photo",
    "doc_kind": "receipt",
    "merchant_name": "Example Grill",
    "category": "restaurant",
}
PROOF_TRIAGE = {**BILL_TRIAGE, "source_kind": "screenshot", "doc_kind": "payment_proof"}

BILL = extract_fixture("restaurant_ae")  # Example Grill, 2025-05-17, AED 173.25
# A GPay screen: who was paid, the amount, the date and the method, no items.
PROOF: dict[str, Any] = {
    **BILL,
    "invoice_no": None,
    "subtotal": None,
    "tax_total": None,
    "payment_method": "upi",
    "line_items": [],
}

SCREENSHOT_TRIAGE = triage_fixture("order_screenshot")
INVOICE_TRIAGE = triage_fixture("amazon_invoice")
INVOICE = extract_fixture("amazon_ae")  # Amazon.ae, 2025-04-03, AED 200.00
ORDER_PAGE = {**INVOICE, "invoice_no": None}
CARD_PROOF_TRIAGE = {**PROOF_TRIAGE, "merchant_name": "Amazon", "category": "ecommerce"}
CARD_PROOF: dict[str, Any] = {
    **ORDER_PAGE,
    "merchant": "Amazon",
    "order_no": None,
    "subtotal": None,
    "tax_total": None,
    "line_items": [],
}


def answers(monkeypatch: pytest.MonkeyPatch, *pairs: tuple[dict[str, Any], dict[str, Any]]) -> None:
    """Triage and extraction answers, one (triage, extraction) pair per upload in turn."""
    fake_triage(monkeypatch, [t for t, _ in pairs])
    fake_extract(monkeypatch, [e for _, e in pairs])


def document(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        found = db.get(Document, document_id)
        assert found is not None
        db.expunge(found)
        return found


def invoice(user_id: uuid.UUID, document_id: uuid.UUID) -> Invoice:
    with user_session(user_id) as db:
        found = db.scalars(select(Invoice).where(Invoice.document_id == document_id)).one()
        db.expunge(found)
        return found


def spend(client: TestClient) -> tuple[str, int]:
    """The Overview's total in AED and invoice count from 2025."""
    response = client.get("/overview", params={"date_from": "2025-01-01"})
    assert response.status_code == 200, response.text
    cards = response.json()["cards"]
    return cards["in_range"]["aed"], cards["purchase_count"]


# --- Acceptance ---


def test_a_proof_for_a_bill_already_uploaded_adds_nothing(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (BILL_TRIAGE, BILL), (PROOF_TRIAGE, PROOF))
    bill = photo(asha_client)
    assert spend(asha_client) == ("173.25", 1)

    proof = screenshot(asha_client)

    linked, paid = invoice(asha.id, proof), invoice(asha.id, bill)
    assert linked.doc_kind == "payment_proof"
    assert (linked.counts_in_totals, linked.linked_invoice_id) == (False, paid.id)
    assert (linked.grand_total, str(linked.date), linked.payment_method) == (
        Decimal("173.25"),
        "2025-05-17",
        "upi",
    )
    assert paid.counts_in_totals
    # Both keep their status: nothing is a duplicate, the bill counts once.
    finished = {S.PROCESSED, S.NEEDS_REVIEW}
    assert {document(asha.id, bill).status, document(asha.id, proof).status} <= finished
    assert spend(asha_client) == ("173.25", 1)

    detail = asha_client.get(f"/invoices/{linked.id}").json()
    assert (detail["counts_in_totals"], detail["linked_invoice_id"]) == (False, str(paid.id))
    rows = {row["id"]: row for row in asha_client.get("/invoices").json()["items"]}
    assert (rows[str(linked.id)]["doc_kind"], rows[str(linked.id)]["counts_in_totals"]) == (
        "payment_proof",
        False,
    )


def test_an_unmatched_proof_adds_its_amount(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (PROOF_TRIAGE, PROOF))
    proof = screenshot(asha_client)

    alone = invoice(asha.id, proof)
    assert (alone.counts_in_totals, alone.linked_invoice_id) == (True, None)
    assert spend(asha_client) == ("173.25", 1)


# --- Re-linking ---


def test_the_bill_arriving_later_takes_the_proof(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (PROOF_TRIAGE, PROOF), (BILL_TRIAGE, BILL))
    proof = screenshot(asha_client)
    assert spend(asha_client) == ("173.25", 1)

    bill = photo(asha_client)

    linked = invoice(asha.id, proof)
    assert (linked.counts_in_totals, linked.linked_invoice_id) == (False, invoice(asha.id, bill).id)
    assert document(asha.id, bill).status in {S.PROCESSED, S.NEEDS_REVIEW}
    assert spend(asha_client) == ("173.25", 1)


def test_a_proof_of_an_order_screenshot_moves_to_the_invoice_that_replaces_it(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(
        monkeypatch,
        (SCREENSHOT_TRIAGE, ORDER_PAGE),
        (CARD_PROOF_TRIAGE, CARD_PROOF),
        (INVOICE_TRIAGE, INVOICE),
    )
    shot, proof = screenshot(asha_client), screenshot(asha_client)
    assert invoice(asha.id, proof).linked_invoice_id == invoice(asha.id, shot).id
    assert spend(asha_client) == ("200.00", 1)

    real = photo(asha_client)

    real_id = invoice(asha.id, real).id
    moved = invoice(asha.id, proof)
    assert (moved.counts_in_totals, moved.linked_invoice_id) == (False, real_id)
    assert invoice(asha.id, shot).linked_invoice_id == real_id
    assert spend(asha_client) == ("200.00", 1)


def test_deleting_the_bill_counts_the_proof_again(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (BILL_TRIAGE, BILL), (PROOF_TRIAGE, PROOF))
    bill, proof = photo(asha_client), screenshot(asha_client)

    assert asha_client.delete(f"/documents/{bill}").status_code == 204
    restored = invoice(asha.id, proof)
    assert (restored.counts_in_totals, restored.linked_invoice_id) == (True, None)
    assert spend(asha_client) == ("173.25", 1)


def test_the_closest_date_wins(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    # Two bills of the same price at the same grill, a day apart: the proof paid the later one.
    earlier = {**BILL, "invoice_no": "T12-0087", "date": "2025-05-16"}
    answers(monkeypatch, (BILL_TRIAGE, earlier), (BILL_TRIAGE, BILL), (PROOF_TRIAGE, PROOF))
    photo(asha_client)
    later = photo(asha_client)
    proof = screenshot(asha_client)
    assert invoice(asha.id, proof).linked_invoice_id == invoice(asha.id, later).id
    assert spend(asha_client) == ("346.50", 2)


def test_checking_again_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (BILL_TRIAGE, BILL), (PROOF_TRIAGE, PROOF))
    bill, proof = photo(asha_client), screenshot(asha_client)
    before = invoice(asha.id, proof)
    events = len(events_of(asha.id, proof))

    assert link_payments(asha.id, proof) == []
    assert link_payments(asha.id, bill) == []
    after = invoice(asha.id, proof)
    assert (after.counts_in_totals, after.linked_invoice_id) == (False, before.linked_invoice_id)
    assert len(events_of(asha.id, proof)) == events


# --- When they match, and when they don't ---


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"grand_total": "174.90"}, id="amount within 1%"),
        pytest.param({"date": "2025-05-19"}, id="2 days later"),
        pytest.param({"date": "2025-05-15"}, id="2 days earlier"),
        pytest.param({"merchant": "EXAMPLE GRILL DUBAI"}, id="longer payee name"),
        pytest.param({"merchant": "Exampel Grill"}, id="misspelt payee"),
    ],
)
def test_it_links_within_the_limits(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,
    asha_client: TestClient,
    changes: dict[str, Any],
) -> None:
    answers(monkeypatch, (BILL_TRIAGE, BILL), (PROOF_TRIAGE, {**PROOF, **changes}))
    bill, proof = photo(asha_client), screenshot(asha_client)
    assert invoice(asha.id, proof).linked_invoice_id == invoice(asha.id, bill).id


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"grand_total": "176.00"}, id="amount over 1% apart"),
        pytest.param({"date": "2025-05-20"}, id="3 days later"),
        pytest.param({"merchant": "City Pharmacy"}, id="another payee"),
        pytest.param({"currency": "INR"}, id="another currency"),
        pytest.param({"date": None}, id="no date"),
    ],
)
def test_it_doesnt_link_outside_them(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,
    asha_client: TestClient,
    changes: dict[str, Any],
) -> None:
    answers(monkeypatch, (BILL_TRIAGE, BILL), (PROOF_TRIAGE, {**PROOF, **changes}))
    photo(asha_client)
    proof = screenshot(asha_client)
    alone = invoice(asha.id, proof)
    assert (alone.counts_in_totals, alone.linked_invoice_id) == (True, None)


def test_a_proof_never_links_to_another_proof(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    # Two screenshots of one payment: neither is the bill. With no items or number to compare,
    # the second is only suggested as a duplicate (S-36.4); once confirmed, it counts once.
    answers(monkeypatch, (PROOF_TRIAGE, PROOF), (PROOF_TRIAGE, PROOF))
    first, second = screenshot(asha_client), screenshot(asha_client)
    assert invoice(asha.id, first).linked_invoice_id is None
    copy = invoice(asha.id, second)
    assert copy.linked_invoice_id is None
    with user_session(asha.id) as db:
        assert db.get(Document, second).possible_duplicate_of == first  # type: ignore[union-attr]
    response = asha_client.post(f"/invoices/{copy.id}/duplicate")
    assert response.status_code == 200, response.text
    assert spend(asha_client) == ("173.25", 1)


def test_another_users_bill_never_takes_the_proof(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,
    ben: User,
    asha_client: TestClient,
    ben_client: TestClient,
) -> None:
    answers(monkeypatch, (BILL_TRIAGE, BILL), (PROOF_TRIAGE, PROOF))
    photo(ben_client)
    proof = screenshot(asha_client)
    assert invoice(asha.id, proof).counts_in_totals
    assert spend(asha_client) == ("173.25", 1)


@pytest.mark.parametrize(
    ("a", "b", "similar"),
    [
        ("example grill", "example grill", True),
        ("zuma", "zuma dubai", True),
        ("swiggy icici", "swiggy", True),  # UPI ID swiggy@icici
        ("carrefour", "carefour", True),
        ("carrefour", "lulu hypermarket", False),
        ("amazon", "noon", False),
    ],
)
def test_similar_merchants(a: str, b: str, similar: bool) -> None:
    left = Merchant(id=uuid.uuid4(), name=a, normalised_name=a, aliases=[])
    right = Merchant(id=uuid.uuid4(), name=b, normalised_name=b, aliases=[])
    assert similar_merchants(left, right) is similar
    assert similar_merchants(left, None) is False


def test_the_prompt_reads_payment_confirmations() -> None:
    system = load_prompt(get_settings().schemas_path).system
    assert "payment confirmation" in system
    assert "never the invoice or order" in system

"""One booking, several documents, and refunds (S-22.2).

A booking site's invoice and the airline's e-ticket sharing a PNR count once (the fuller breakdown
wins); a refund is stored negative, reduces spending and is linked to what it refunds.

The pipeline runs inline; triage and extraction answer from recorded fixtures, never an AI service.
The near-duplicate check is on, to show it leaves refunds and bookings alone.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents.bookings import link_bookings
from app.extraction.models import InvoiceExtraction
from app.fx.rates import set_manual
from app.models import Document, DocumentStatus, Invoice, LineItem, User, Warranty
from app.pipeline import tasks
from app.pipeline.save import as_refund, booking_refs
from app.registry.admin import system_session
from app.warranties.service import refresh_invoice_warranties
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
FINISHED = {S.PROCESSED, S.NEEDS_REVIEW}
AED_PER_INR = Decimal("0.044")
BOOKED_ON = dt.date(2026, 11, 2)
REFUNDED_ON = dt.date(2026, 11, 10)


@pytest.fixture(autouse=True)
def check_duplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "CHECK_DUPLICATES", True)


@pytest.fixture(autouse=True)
def inr_rates(db: Session) -> None:
    with system_session() as system:
        for day in (BOOKED_ON, REFUNDED_ON):
            set_manual(system, "INR", day, AED_PER_INR)
        system.commit()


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


def pdf_like(client: TestClient) -> uuid.UUID:
    """An uploaded document, different bytes each time."""
    return upload(client, receipt(size=(800 + next(_SIZE), 1100)), name="booking.jpg")


# --- Documents of one Mumbai-Dubai booking ---

_TICKET_TRIAGE = triage_fixture("flight_ticket")
INDIA = {**_TICKET_TRIAGE, "country": "IN", "currency": "INR"}
MMT_TRIAGE = {**INDIA, "doc_kind": "tax_invoice", "merchant_name": "MakeMyTrip"}
INDIGO_TRIAGE = {**INDIA, "merchant_name": "IndiGo"}
REFUND_TRIAGE = {**INDIA, "doc_kind": "refund", "merchant_name": "IndiGo"}

_SEGMENT = {
    "origin": "BOM",
    "destination": "DXB",
    "departure_date": "2026-12-20",
    "departure_time": "04:10",
    "arrival_date": "2026-12-20",
    "flight_number": "6E 1451",
    "cabin": "Economy",
}
_TRAVEL = {
    "booking_type": "flight",
    "booking_channel": None,
    "passengers": [{"name": "EXAMPLE/ASHA MS", "passenger_type": "adult", "ticket_number": None}],
    "base_fare": "14000.00",
    "taxes_and_fees": "2500.00",
    "tax_breakdown": [],
    "add_ons": [],
    "hotel_name": None,
    "hotel_city": None,
    "check_in": None,
    "check_out": None,
    "nights": None,
    "rooms": None,
}


def _line(description: str, amount: str) -> dict[str, Any]:
    return {
        "description": description,
        "qty": "1",
        "unit": None,
        "unit_price": amount,
        "line_total": amount,
        "tax_rate": None,
        "tax_amount": None,
    }


def _bill(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "merchant": None,
        "invoice_no": None,
        "order_no": None,
        "date": BOOKED_ON.isoformat(),
        "currency": "INR",
        "subtotal": None,
        "tax_total": None,
        "discount": None,
        "shipping": None,
        "grand_total": None,
        "payment_method": "card",
        "card_last4": "4321",
        "line_items": [],
        "category_fields": {},
    }
    return {**base, **fields}


# MakeMyTrip prints its own booking ID and, next to the flight, IndiGo's PNR; with the fare, the
# taxes broken down and its convenience fee.
MMT = _bill(
    merchant="MakeMyTrip",
    invoice_no="MMT/2026/88412",
    subtotal="16850.00",
    grand_total="16850.00",
    line_items=[
        _line("Base fare", "14000.00"),
        _line("Taxes and fees", "2500.00"),
        _line("Convenience fee", "350.00"),
    ],
    category_fields={
        **_TRAVEL,
        "booking_reference": "NF2A1B3C4D",
        "booking_channel": "MakeMyTrip",
        "supplier_references": None,
        "segments": [{**_SEGMENT, "pnr": "Q4XZ7P"}],
        "tax_breakdown": [
            {"code": "K3", "name": "GST", "amount": "700.00"},
            {"code": "YR", "name": "Carrier charge", "amount": "1800.00"},
        ],
    },
)
# IndiGo's e-ticket: the same PNR, written another way, and less detail.
INDIGO = _bill(
    merchant="IndiGo",
    invoice_no=None,
    grand_total="16500.00",
    line_items=[_line("Airfare", "14000.00"), _line("Taxes", "2500.00")],
    category_fields={
        **_TRAVEL,
        "booking_reference": "q4x-z7p",
        "supplier_references": None,
        "segments": [_SEGMENT],
    },
)
# The cancellation: fare and taxes back, a cancellation charge kept.
REFUND = _bill(
    merchant="IndiGo",
    invoice_no="CN-55120",
    date=REFUNDED_ON.isoformat(),
    grand_total="13000.00",
    line_items=[
        _line("Fare refunded", "14000.00"),
        _line("Taxes refunded", "2500.00"),
        _line("Cancellation charge", "-3500.00"),
    ],
    category_fields={
        **_TRAVEL,
        "booking_reference": "Q4XZ7P",
        "supplier_references": None,
        "segments": [_SEGMENT],
        "base_fare": None,
        "taxes_and_fees": None,
    },
)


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


def counts(user_id: uuid.UUID, document_id: uuid.UUID) -> tuple[bool, uuid.UUID | None]:
    found = invoice(user_id, document_id)
    return found.counts_in_totals, found.linked_invoice_id


def spend(client: TestClient) -> tuple[str, int]:
    """The Overview's total in AED and invoice count from 2026."""
    response = client.get("/overview", params={"date_from": "2026-01-01", "date_to": "2026-12-31"})
    assert response.status_code == 200, response.text
    cards = response.json()["cards"]
    return cards["in_range"]["aed"], cards["purchase_count"]


def aed(inr: str) -> str:
    return str((Decimal(inr) * AED_PER_INR).quantize(Decimal("0.01")))


# --- Acceptance ---


def test_a_booking_sites_invoice_and_the_airlines_ticket_count_once_and_a_refund_reduces_it(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (INDIGO_TRIAGE, INDIGO), (MMT_TRIAGE, MMT), (REFUND_TRIAGE, REFUND))
    indigo = pdf_like(asha_client)
    assert counts(asha.id, indigo) == (True, None)
    assert spend(asha_client) == (aed("16500.00"), 1)

    # MakeMyTrip's invoice, with the fuller breakdown, takes over the booking.
    mmt = pdf_like(asha_client)
    mmt_id = invoice(asha.id, mmt).id
    assert counts(asha.id, mmt) == (True, None)
    assert counts(asha.id, indigo) == (False, mmt_id)
    assert invoice(asha.id, mmt).booking_refs == ["nf2a1b3c4d", "q4xz7p"]
    assert invoice(asha.id, indigo).booking_refs == ["q4xz7p"]
    assert spend(asha_client) == (aed("16850.00"), 1)
    # Both stay finished: neither is a duplicate.
    assert {document(asha.id, indigo).status, document(asha.id, mmt).status} <= FINISHED

    # The cancellation refund is stored negative, linked to the booking, and reduces spending.
    refund = pdf_like(asha_client)
    money_back = invoice(asha.id, refund)
    assert money_back.doc_kind == "refund"
    assert (money_back.grand_total, money_back.grand_total_aed) == (
        Decimal("-13000.00"),
        Decimal(aed("-13000.00")),
    )
    assert counts(asha.id, refund) == (True, mmt_id)
    assert document(asha.id, refund).status == S.PROCESSED  # its sums still add up
    assert spend(asha_client) == (aed("3850.00"), 2)

    detail = asha_client.get(f"/invoices/{money_back.id}").json()
    assert (detail["doc_kind"], detail["linked_invoice_id"]) == ("refund", str(mmt_id))
    lines = [line["line_total"] for line in detail["line_items"]]
    assert lines == ["-14000.00", "-2500.00", "3500.00"]
    ticket = asha_client.get(f"/invoices/{invoice(asha.id, indigo).id}").json()
    assert (ticket["counts_in_totals"], ticket["linked_invoice_id"]) == (False, str(mmt_id))


# --- Which document counts ---


def test_the_fuller_document_counts_whichever_came_first(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (MMT_TRIAGE, MMT), (INDIGO_TRIAGE, INDIGO))
    mmt, indigo = pdf_like(asha_client), pdf_like(asha_client)
    assert counts(asha.id, mmt) == (True, None)
    assert counts(asha.id, indigo) == (False, invoice(asha.id, mmt).id)
    assert spend(asha_client) == (aed("16850.00"), 1)


def test_on_a_tie_the_earliest_upload_counts(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    again = {**INDIGO, "invoice_no": "6E-TKT-2"}  # same breakdown, another copy of the ticket
    answers(monkeypatch, (INDIGO_TRIAGE, INDIGO), (INDIGO_TRIAGE, again))
    first, second = pdf_like(asha_client), pdf_like(asha_client)
    assert counts(asha.id, first) == (True, None)
    assert counts(asha.id, second) == (False, invoice(asha.id, first).id)
    assert spend(asha_client) == (aed("16500.00"), 1)


def test_references_link_through_a_third_document(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    # The hotel's confirmation shares nothing with the airline ticket, but the booking site's
    # invoice prints both references: all three are one booking.
    hotel = _bill(
        merchant="Example Hotel",
        grand_total="9000.00",
        line_items=[_line("2 nights", "9000.00")],
        category_fields={**_TRAVEL, "booking_reference": "HTL-77812", "segments": None},
    )
    package = {
        **MMT,
        "category_fields": {**MMT["category_fields"], "supplier_references": ["HTL77812"]},
    }
    answers(
        monkeypatch,
        (INDIGO_TRIAGE, INDIGO),
        ({**INDIA, "doc_kind": "hotel_booking", "merchant_name": "Example Hotel"}, hotel),
        (MMT_TRIAGE, package),
    )
    indigo, stay = pdf_like(asha_client), pdf_like(asha_client)
    assert spend(asha_client) == (aed("25500.00"), 2)  # two bookings, as far as we know

    mmt = pdf_like(asha_client)
    winner = invoice(asha.id, mmt).id
    assert counts(asha.id, indigo) == (False, winner)
    assert counts(asha.id, stay) == (False, winner)
    assert spend(asha_client) == (aed("16850.00"), 1)


def test_another_booking_is_left_alone(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    # Two trips at the same fare, booked the same day: two ticket numbers, two PNRs.
    first_trip = {**INDIGO, "invoice_no": "6E-TKT-1"}
    other = {
        **INDIGO,
        "invoice_no": "6E-TKT-2",
        "category_fields": {**INDIGO["category_fields"], "booking_reference": "ZZ9QQ1"},
    }
    answers(monkeypatch, (INDIGO_TRIAGE, first_trip), (INDIGO_TRIAGE, other))
    first, second = pdf_like(asha_client), pdf_like(asha_client)
    assert counts(asha.id, first) == (True, None)
    assert counts(asha.id, second) == (True, None)
    assert spend(asha_client) == (aed("33000.00"), 2)


# --- Refunds ---


def test_a_refund_before_its_booking_is_linked_when_the_booking_arrives(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (REFUND_TRIAGE, REFUND), (INDIGO_TRIAGE, INDIGO), (MMT_TRIAGE, MMT))
    refund = pdf_like(asha_client)
    assert counts(asha.id, refund) == (True, None)
    assert spend(asha_client) == (aed("-13000.00"), 1)

    indigo = pdf_like(asha_client)
    assert counts(asha.id, refund) == (True, invoice(asha.id, indigo).id)

    # The booking moves to MakeMyTrip's invoice, and the refund follows it.
    mmt = pdf_like(asha_client)
    assert counts(asha.id, refund) == (True, invoice(asha.id, mmt).id)
    assert spend(asha_client) == (aed("3850.00"), 2)


def test_a_shop_credit_note_is_linked_by_order_number_and_never_a_duplicate(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    bill_triage = triage_fixture("amazon_invoice")
    bill = extract_fixture("amazon_ae")  # Amazon.ae, 2025-04-03, AED 200.00
    # The credit note for the mouse prints the invoice's own number and its order number.
    credit = {
        **bill,
        "date": "2025-04-09",
        "subtotal": "95.24",
        "tax_total": "4.76",
        "grand_total": "100.00",
        "line_items": [bill["line_items"][1]],
    }
    answers(monkeypatch, (bill_triage, bill), ({**bill_triage, "doc_kind": "refund"}, credit))
    original, note = pdf_like(asha_client), pdf_like(asha_client)

    assert counts(asha.id, note) == (True, invoice(asha.id, original).id)
    assert invoice(asha.id, note).grand_total == Decimal("-100.00")
    assert {document(asha.id, original).status, document(asha.id, note).status} <= FINISHED
    response = asha_client.get("/overview", params={"date_from": "2025-01-01"})
    assert response.json()["cards"]["in_range"]["aed"] == "100.00"


def test_a_refund_never_replaces_an_order_screenshot(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    shot_triage = triage_fixture("order_screenshot")
    order_page = {**extract_fixture("amazon_ae"), "invoice_no": None}
    refund = {**order_page, "date": "2025-04-09"}
    answers(
        monkeypatch,
        (shot_triage, order_page),
        ({**triage_fixture("amazon_invoice"), "doc_kind": "refund"}, refund),
    )
    shot = upload(asha_client, receipt(size=(700, 1400), fmt="PNG"), name="order.png")
    pdf_like(asha_client)
    assert counts(asha.id, shot) == (True, None)


def test_a_refund_printed_negative_stays_negative() -> None:
    printed = InvoiceExtraction.model_validate(
        {**REFUND, "grand_total": "-13000.00", "line_items": [_line("Refund", "-13000.00")]}
    )
    assert as_refund(printed) == printed
    flipped = as_refund(InvoiceExtraction.model_validate(REFUND))
    assert flipped.grand_total == Decimal("-13000.00")
    assert [line.line_total for line in flipped.line_items] == [
        Decimal("-14000.00"),
        Decimal("-2500.00"),
        Decimal("3500.00"),
    ]
    assert flipped.line_items[0].unit_price == Decimal("-14000.00")


def test_a_refunds_lines_get_no_warranty(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (REFUND_TRIAGE, REFUND))
    refund = invoice(asha.id, pdf_like(asha_client))
    with user_session(asha.id) as db:
        given_back = update(LineItem).where(LineItem.invoice_id == refund.id)
        db.execute(given_back.values(purchase_nature="durable"))
        assert refresh_invoice_warranties(db, asha.id, refund.id) == 0
        assert db.scalar(select(func.count()).select_from(Warranty)) == 0


# --- References ---


def test_booking_refs_are_every_reference_printed_once() -> None:
    fields = {
        "booking_reference": "NF2A 1B3C4D",
        "supplier_references": ["Q4X-Z7P", "HTL77812", None],
        "segments": [{"pnr": "q4xz7p"}, {"pnr": "AB12CD"}, {"pnr": None}, "junk"],
    }
    assert booking_refs(fields) == ["nf2a1b3c4d", "q4xz7p", "htl77812", "ab12cd"]
    assert booking_refs({}) == []


# --- Deleting, running again, isolation ---


def test_deleting_the_document_that_counts_hands_the_booking_on(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (INDIGO_TRIAGE, INDIGO), (MMT_TRIAGE, MMT), (REFUND_TRIAGE, REFUND))
    indigo, mmt, refund = pdf_like(asha_client), pdf_like(asha_client), pdf_like(asha_client)
    assert counts(asha.id, refund) == (True, invoice(asha.id, mmt).id)

    assert asha_client.delete(f"/documents/{mmt}").status_code == 204

    assert counts(asha.id, indigo) == (True, None)
    assert counts(asha.id, refund) == (True, invoice(asha.id, indigo).id)
    assert spend(asha_client) == (aed("3500.00"), 2)


def test_checking_again_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (INDIGO_TRIAGE, INDIGO), (MMT_TRIAGE, MMT), (REFUND_TRIAGE, REFUND))
    indigo, mmt, refund = pdf_like(asha_client), pdf_like(asha_client), pdf_like(asha_client)
    before = {d: counts(asha.id, d) for d in (indigo, mmt, refund)}
    events = {d: len(events_of(asha.id, d)) for d in (indigo, mmt, refund)}

    for d in (indigo, mmt, refund):
        assert link_bookings(asha.id, d) == ([invoice(asha.id, indigo).id] if d != refund else [])

    assert {d: counts(asha.id, d) for d in (indigo, mmt, refund)} == before
    assert {d: len(events_of(asha.id, d)) for d in (indigo, mmt, refund)} == events


def test_another_users_booking_is_never_linked(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,
    ben: User,
    asha_client: TestClient,
    ben_client: TestClient,
) -> None:
    answers(monkeypatch, (MMT_TRIAGE, MMT), (INDIGO_TRIAGE, INDIGO), (REFUND_TRIAGE, REFUND))
    pdf_like(asha_client)
    ticket, refund = pdf_like(ben_client), pdf_like(ben_client)
    ben_ticket = invoice(ben.id, ticket)
    assert counts(ben.id, ticket) == (True, None)
    assert counts(ben.id, refund) == (True, ben_ticket.id)
    assert spend(asha_client) == (aed("16850.00"), 1)

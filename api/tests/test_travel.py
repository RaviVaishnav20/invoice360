"""Travel category schema (S-22.1): the travel layer, triage v3's boarding-pass rule, purchase type
`travel` on bookings, and the generated airline and booking-site types' fallbacks.

Answers come from recorded fixtures; no test calls an AI service.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.categorise.nature import is_travel_booking
from app.config import get_settings
from app.db import user_session
from app.extraction.schema import CATEGORY_VERSIONS
from app.models import CategorySource, Invoice, LineItem, User
from app.pipeline.extract import load_prompt, plan_for
from app.pipeline.triage import PROMPT_VERSION as TRIAGE_VERSION
from app.pipeline.triage import load_prompt as load_triage_prompt
from app.registry.admin import system_session
from app.registry.redact import redact
from app.registry.seed import fallback_key, read_seed_files
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    FULL_PATH,
    extract_fixture,
    fake_extract,
    fake_triage,
    path_of,
    receipt,
    triage_fixture,
    upload,
)
from tests.test_categories import load_migration
from tests.test_categorise import category_id

SCHEMAS = get_settings().schemas_path
TICKET = "emirates_eticket_ae"


@pytest.fixture
def seeded(db: Session) -> None:
    with system_session() as system:
        load_migration().seed(system.connection())
        system.commit()


@pytest.fixture
def asha(db: Session, seeded: None) -> User:
    return make_user(db)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


def invoice_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Invoice:
    with user_session(user_id) as db:
        return db.scalars(select(Invoice).where(Invoice.document_id == document_id)).one()


def natures(user_id: uuid.UUID, invoice_id: uuid.UUID) -> dict[str, str | None]:
    with user_session(user_id) as db:
        rows = db.scalars(select(LineItem).where(LineItem.invoice_id == invoice_id))
        return {row.description_raw: row.purchase_nature for row in rows}


# --- The layer ---------------------------------------------------------------------------------


def test_the_travel_layer_is_in_use_and_joined_to_the_base() -> None:
    # v2 (S-22.2) reads supplier references and PNRs; v3 (S-34.20) each segment's airline; v4
    # (S-34.35) cab rides and train numbers.
    assert CATEGORY_VERSIONS["travel"] == 4
    plan = plan_for(SCHEMAS, load_prompt(SCHEMAS), {**triage_fixture("flight_ticket")})
    assert plan.category == "travel"
    assert len(plan.schema["allOf"]) == 2
    fields = plan.schema["allOf"][1]["properties"]["category_fields"]["properties"]
    assert {
        "booking_reference",
        "supplier_references",
        "booking_channel",
        "passengers",
        "segments",
        "base_fare",
        "taxes_and_fees",
        "tax_breakdown",
        "add_ons",
        "check_in",
        "check_out",
        "nights",
    } <= set(fields)
    segment = fields["segments"]["items"]["properties"]
    assert {"origin", "destination", "departure_date", "flight_number", "pnr"} <= set(segment)
    assert "ticket_number" in fields["passengers"]["items"]["properties"]
    assert "Document category: travel" in plan.system


def test_airline_and_booking_site_types_fall_back_to_a_generic_travel_type() -> None:
    keys = {seed.key for seed in read_seed_files(SCHEMAS)}
    assert {fallback_key("AE", "travel"), fallback_key("IN", "travel")} <= keys


def test_passenger_names_never_reach_a_generated_type() -> None:
    fields = redact(extract_fixture(TICKET)["category_fields"])
    assert "passengers" not in fields
    assert "EXAMPLE/ASHA" not in str(fields)
    assert fields["segments"][0]["origin"] == "DXB"


# --- Through the pipeline ---------------------------------------------------------------------


def test_an_emirates_eticket_extracts_route_date_passengers_and_fares(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, "flight_ticket")
    fake_extract(monkeypatch, TICKET)
    document_id = upload(asha_client, receipt())

    assert path_of(asha.id, document_id) == FULL_PATH
    invoice = invoice_of(asha.id, document_id)
    assert invoice.doc_kind == "flight_ticket"
    assert invoice.extras is not None and invoice.extras["category"] == "travel"
    fields: dict[str, Any] = invoice.extras["category_fields"]
    assert fields["booking_reference"] == "K7QX2M"
    assert [(s["origin"], s["destination"], s["departure_date"]) for s in fields["segments"]] == [
        ("DXB", "LHR", "2027-01-14"),
        ("LHR", "DXB", "2027-01-28"),
    ]
    assert [p["name"] for p in fields["passengers"]] == ["EXAMPLE/ASHA MS"]
    assert (fields["base_fare"], fields["taxes_and_fees"]) == ("2450.00", "715.00")
    assert sum(float(t["amount"]) for t in fields["tax_breakdown"]) == 715.0
    # Every line of the ticket is travel, even with no category, so none becomes a product.
    assert natures(asha.id, invoice.id) == {
        "Air fare": "travel",
        "Taxes, fees and carrier-imposed charges": "travel",
    }

    detail = asha_client.get(f"/invoices/{invoice.id}").json()
    assert {line["purchase_nature"] for line in detail["line_items"]} == {"travel"}
    with user_session(asha.id) as db:
        products = db.scalars(select(LineItem.product_id).where(LineItem.invoice_id == invoice.id))
        assert set(products) == {None}


def test_a_boarding_pass_is_not_a_bill(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, "boarding_pass")
    router = fake_extract(monkeypatch, TICKET)
    document_id = upload(asha_client, receipt())

    assert path_of(asha.id, document_id)[-1] == ("triage", "not_a_bill")
    assert router.requests == []
    response = asha_client.get(f"/documents/{document_id}")
    assert response.json()["rejection_reason"] == "Boarding pass, no purchase"


def test_triage_says_boarding_passes_are_not_bills_and_v2_is_kept() -> None:
    # v3's rule (S-22.1), carried into v4 (S-34.11) and v5 (S-34.12); v6 (S-34.20) reads them as
    # travel records instead (`tests/test_flights.py`), and v7, v8 and v9 keep that.
    assert TRIAGE_VERSION == "triage/v9"
    prompt = load_triage_prompt(SCHEMAS)
    assert "boarding pass" in prompt.system and "check-in reminder" in prompt.system
    assert "boarding pass" in str(prompt.schema["properties"]["doc_kind"]["description"])
    v2 = (SCHEMAS / "triage" / "v2" / "prompt.md").read_text("utf-8")
    assert "boarding pass" not in v2


# --- Purchase type ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("doc_kind", "category", "travel"),
    [
        ("flight_ticket", "travel", True),
        ("hotel_booking", None, True),
        ("receipt", "travel", True),  # a taxi or train receipt read as travel
        ("tax_invoice", "ecommerce", False),
        (None, None, False),
    ],
)
def test_which_invoices_are_travel_bookings(
    doc_kind: str | None, category: str | None, travel: bool
) -> None:
    invoice = Invoice(doc_kind=doc_kind, extras={"category": category} if category else None)
    assert is_travel_booking(invoice) is travel


def test_a_line_the_user_recategorised_keeps_its_own_purchase_type(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, {**triage_fixture("flight_ticket"), "doc_kind": "hotel_booking"})
    fake_extract(monkeypatch, TICKET)
    invoice = invoice_of(asha.id, upload(asha_client, receipt()))
    detail = asha_client.get(f"/invoices/{invoice.id}").json()
    fees = detail["line_items"][1]

    response = asha_client.put(
        f"/invoices/{invoice.id}/lines/{fees['id']}/category",
        json={"category_id": str(category_id(("Electronics", "Laptop")))},
    )

    assert response.status_code == 200, response.text
    lines = response.json()["line_items"]
    assert lines[0]["purchase_nature"] == "travel"
    assert lines[1]["purchase_nature"] == "durable"  # AED 715 under Electronics
    with user_session(asha.id) as db:
        line = db.get(LineItem, uuid.UUID(fees["id"]))
        assert line is not None and line.category_source == CategorySource.USER.value

"""Travel: every flight I've taken (S-34.20).

Flights from flight tickets (one row per segment, with every passenger and a share of the price),
from travel records (boarding passes and itineraries: triage v6's `travel_record`, read with no
spend), the same flight from two documents as one row, the user's edits surviving a sync, the
Travel API, the "Airline emails since 2017" search, isolation and "view as". Answers come from
recorded fixtures; no test calls an AI service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.documents.service import delete_document
from app.flights.people import person
from app.flights.sync import normalise_flight_number, share, sync_flights
from app.google.label import default_tick
from app.google.search import build_query
from app.ledger import SPEND_LEDGER
from app.llm.base import check_request
from app.llm.schema_adapter import to_strict
from app.models import Document, Flight, FlightDocument, Invoice, User, UserRole
from app.pipeline.travel_record import PROMPT_VERSION, check_model, load_prompt
from app.pipeline.triage import route
from app.storage import get_storage
from app.trips.airports import airport, distance_km
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.pipeline_helpers import (
    TRAVEL_RECORD_FIXTURES,
    extract_fixture,
    fake_extract,
    fake_travel_record,
    fake_triage,
    path_of,
    receipt,
    travel_record_fixture,
    triage_fixture,
    upload,
)
from tests.test_travel import seeded  # noqa: F401 - fixture

D = Decimal
SCHEMAS = get_settings().schemas_path
FAMILY_TICKET = "emirates_family_eticket_ae"


@pytest.fixture
def asha(db: Session, seeded: None) -> User:  # noqa: F811
    return make_user(db)


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def named(place: dict[str, Any]) -> dict[str, Any]:
    """A place without its coordinates."""
    return {name: place[name] for name in ("code", "label", "country")}


def flights_of(user_id: uuid.UUID, *, hidden: bool = False) -> list[Flight]:
    with user_session(user_id) as db:
        query = select(Flight).order_by(Flight.flight_date, Flight.flight_number)
        if not hidden:
            query = query.where(Flight.excluded.is_(False))
        found = list(db.scalars(query))
        db.expunge_all()
        return found


def documents_of(user_id: uuid.UUID, flight_id: uuid.UUID) -> set[uuid.UUID]:
    with user_session(user_id) as db:
        return set(
            db.scalars(
                select(FlightDocument.document_id).where(FlightDocument.flight_id == flight_id)
            )
        )


def sync(user_id: uuid.UUID) -> None:
    with user_session(user_id) as db:
        sync_flights(db, user_id)
        db.commit()


_uploads = iter(range(1, 1000))


def image() -> bytes:
    """A receipt photo unlike the ones before, so no upload is taken for a duplicate."""
    return receipt(size=(900, 1200 + next(_uploads)))


def upload_ticket(monkeypatch: pytest.MonkeyPatch, client: TestClient, name: str) -> uuid.UUID:
    fake_triage(monkeypatch, "flight_ticket")
    fake_extract(monkeypatch, name)
    return upload(client, image())


def upload_record(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, answer: str | dict[str, Any]
) -> uuid.UUID:
    fake_triage(monkeypatch, "travel_record")
    fake_travel_record(monkeypatch, answer)
    return upload(client, image())


# --- Reading names, numbers and places -----------------------------------------------------------


def test_flight_numbers_are_read_one_way() -> None:
    assert normalise_flight_number("EK 001") == "EK1"
    assert normalise_flight_number("6e2134") == "6E2134"
    assert normalise_flight_number("AI 101A") == "AI101A"
    assert normalise_flight_number("Emirates") is None
    assert normalise_flight_number(None) is None
    assert normalise_flight_number("IX000") is None  # S-34.28: no number was printed


def test_a_price_is_shared_over_the_legs_to_the_cent() -> None:
    assert share(D("3165.00"), 2) == [D("1582.50"), D("1582.50")]
    assert share(D("100.00"), 3) == [D("33.33"), D("33.33"), D("33.34")]
    assert sum(share(D("100.00"), 3)) == D("100.00")


def test_a_passenger_is_one_person_however_printed() -> None:
    assert person("SHARMA/ASHA MS") == "Asha Sharma"
    assert person("EXAMPLE/RAVI MR") == "Ravi Example"
    assert person("Mr. Ravi Example") == "Ravi Example"
    assert person("Asha van Dijk") == "Asha van Dijk"


def test_airports_have_coordinates_and_a_distance() -> None:
    dxb, lhr = airport("dxb"), airport("LHR")
    assert dxb is not None and lhr is not None
    assert (dxb.city, dxb.country, lhr.city) == ("Dubai", "AE", "London")
    assert 5400 < distance_km(dxb, lhr) < 5550
    assert airport("XQZ") is None and airport("Dubai") is None


# --- Prompts -------------------------------------------------------------------------------------


def test_the_travel_record_schema_is_valid_and_strict_mode_accepts_it() -> None:
    prompt = load_prompt(SCHEMAS)
    check_request([{"role": "user", "content": prompt.user}], prompt.schema, "travel_record")
    strict = to_strict(prompt.schema)
    assert set(strict["required"]) == set(strict["properties"])
    assert "{page_count}" in prompt.user and "{region_rules}" in prompt.system
    assert "{errors}" in prompt.repair


@pytest.mark.parametrize("name", sorted(p.stem for p in TRAVEL_RECORD_FIXTURES.glob("*.json")))
def test_every_recorded_travel_record_matches_the_schema(name: str) -> None:
    schema = load_prompt(SCHEMAS).schema
    assert list(Draft202012Validator(schema).iter_errors(travel_record_fixture(name))) == []
    check_model(travel_record_fixture(name))


def test_triage_v6_knows_travel_records_and_v5_is_kept() -> None:
    v5 = (SCHEMAS / "triage" / "v5" / "schema.json").read_text("utf-8")
    v6 = (SCHEMAS / "triage" / "v6" / "schema.json").read_text("utf-8")
    assert '"travel_record"' not in v5 and '"travel_record"' in v6
    assert route(triage_fixture("travel_record")) == (None, None)  # goes on to the extract stage


# --- From documents ------------------------------------------------------------------------------


def test_a_ticket_for_two_passengers_and_two_legs_gives_two_flights_with_both_names(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    document_id = upload_ticket(monkeypatch, client, FAMILY_TICKET)
    outbound, back = flights_of(asha.id)

    assert (outbound.flight_date, outbound.flight_number) == (dt.date(2027, 1, 14), "EK1")
    assert (outbound.origin, outbound.destination) == ("DXB", "LHR")
    assert (back.flight_number, back.origin, back.destination) == ("EK2", "LHR", "DXB")
    for flight in (outbound, back):
        assert flight.passengers == ["EXAMPLE/ASHA MS", "EXAMPLE/RAVI MR"]
        assert (flight.airline, flight.cabin, flight.booking_reference) == (
            "Emirates",
            "Economy",
            "K7QX2M",
        )
        assert (flight.amount, flight.currency, flight.amount_aed) == (
            D("3165.00"),
            "AED",
            D("3165.00"),
        )
        assert flight.invoice_id is not None and flight.source == "auto"
        assert documents_of(asha.id, flight.id) == {document_id}
    assert outbound.departure_time == "07:45"


def test_a_boarding_pass_adds_a_flight_and_no_spend(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    extract = fake_extract(monkeypatch)  # never asked: a travel record is no invoice
    router = fake_travel_record(monkeypatch)
    fake_triage(monkeypatch, "travel_record")
    document_id = upload(client, image())

    assert path_of(asha.id, document_id)[-2:] == [
        ("triage", "extracting"),
        ("extracting", "processed"),
    ]
    assert extract.requests == []
    [request] = router.requests
    assert request["schema_name"] == "travel_record"
    assert request["context"].prompt_version == PROMPT_VERSION
    with user_session(asha.id) as db:
        document = db.get_one(Document, document_id)
        assert document.doc_kind == "travel_record" and document.rejection_reason is None
        assert db.scalar(select(func.count()).select_from(Invoice)) == 0
        spend = select(func.count()).select_from(SPEND_LEDGER)
        assert db.scalar(spend.where(SPEND_LEDGER.c.user_id == asha.id)) == 0

    [flight] = flights_of(asha.id)
    assert (flight.flight_number, flight.flight_date, flight.origin, flight.destination) == (
        "EK1",
        dt.date(2027, 1, 14),
        "DXB",
        "LHR",
    )
    assert flight.passengers == ["EXAMPLE/ASHA MS"]
    assert (flight.amount, flight.currency, flight.invoice_id) == (None, None, None)
    assert documents_of(asha.id, flight.id) == {document_id}


def test_an_itinerary_without_airline_names_takes_them_from_the_flight_number(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    upload_record(monkeypatch, client, "indigo_itinerary_email")
    out, back = flights_of(asha.id)
    assert (out.flight_number, out.airline, back.flight_number) == ("6E345", "IndiGo", "6E346")


def test_the_same_flight_from_a_ticket_and_a_boarding_pass_is_one_row(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    ticket = upload_ticket(monkeypatch, client, FAMILY_TICKET)
    boarding = upload_record(monkeypatch, client, "emirates_boarding_pass")

    outbound, back = flights_of(asha.id)
    assert documents_of(asha.id, outbound.id) == {ticket, boarding}
    assert documents_of(asha.id, back.id) == {ticket}
    assert outbound.passengers == ["EXAMPLE/ASHA MS", "EXAMPLE/RAVI MR"]  # one Asha
    assert outbound.amount == D("3165.00")  # the ticket's price stays


def test_two_bookings_on_the_same_flight_are_two_rows(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    upload_record(monkeypatch, client, "emirates_boarding_pass")
    other = {
        **travel_record_fixture(),
        "booking_reference": "ZZ99YY",
        "passengers": ["OTHER/BEN MR"],
    }
    upload_record(monkeypatch, client, other)
    assert len(flights_of(asha.id)) == 2


def test_syncing_twice_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    upload_ticket(monkeypatch, client, FAMILY_TICKET)
    upload_record(monkeypatch, client, "emirates_boarding_pass")
    before = [(f.id, f.passengers, f.amount) for f in flights_of(asha.id)]
    sync(asha.id)
    sync(asha.id)
    assert [(f.id, f.passengers, f.amount) for f in flights_of(asha.id)] == before


def test_deleting_its_documents_removes_a_flight(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    ticket = upload_ticket(monkeypatch, client, FAMILY_TICKET)
    boarding = upload_record(monkeypatch, client, "emirates_boarding_pass")
    for document_id, left in ((ticket, 1), (boarding, 0)):
        with user_session(asha.id) as db:
            delete_document(db, get_storage(), db.get_one(Document, document_id))
            db.commit()
        assert len(flights_of(asha.id)) == left
    # The boarding pass alone kept EK 1, without the ticket's price.


# --- The Travel page -----------------------------------------------------------------------------


def test_the_travel_page_lists_flights_with_totals_and_filters(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    upload_ticket(monkeypatch, client, FAMILY_TICKET)
    upload_record(monkeypatch, client, "indigo_itinerary_email")

    body = client.get("/flights").json()
    assert [f["flight_number"] for f in body["flights"]] == ["EK2", "EK1", "6E346", "6E345"]
    first = body["flights"][1]
    assert named(first["origin_place"]) == {"code": "DXB", "label": "Dubai", "country": "AE"}
    assert first["destination_place"]["label"] == "London"
    assert first["people"] == ["Asha Example", "Ravi Example"]
    assert first["amount"] == "3165.00" and first["documents"][0]["invoice_id"] is not None
    assert body["totals"]["flights"] == 4
    assert body["totals"]["countries"] == 3  # AE, GB, IN
    assert body["totals"]["airlines"] == 2
    assert body["totals"]["distance_km"] > 11_000
    assert body["years"] == [{"year": 2027, "flights": 2}, {"year": 2019, "flights": 2}]
    assert body["options"]["people"] == ["Asha Example", "Ravi Example"]
    assert body["options"]["countries"] == ["AE", "GB", "IN"]

    ravi = client.get("/flights", params={"person": "Ravi Example"}).json()
    assert [f["flight_number"] for f in ravi["flights"]] == ["EK2", "EK1"]
    assert client.get("/flights", params={"year": 2019}).json()["totals"]["flights"] == 2
    by_year = client.get("/flights", params={"year": 2019}).json()["years"]
    assert len(by_year) == 2  # the timeline keeps every year
    assert client.get("/flights", params={"country": "gb"}).json()["totals"]["flights"] == 2
    assert client.get("/flights", params={"airline": "indigo"}).json()["totals"]["flights"] == 2


def test_a_flight_added_by_hand_stays_and_can_be_removed(asha: User, client: TestClient) -> None:
    response = client.post(
        "/flights",
        json={
            "flight_date": "2018-06-02",
            "origin": "auh",
            "destination": "COK",
            "flight_number": "ey 280",
            "passengers": ["Asha Example"],
            "amount": "850.00",
            "currency": "AED",
        },
    )
    assert response.status_code == 201, response.text
    added = response.json()
    assert (added["flight_number"], added["origin"], added["airline"]) == (
        "EY280",
        "AUH",
        "Etihad Airways",
    )
    assert added["amount_aed"] == "850.00" and added["source"] == "user"
    sync(asha.id)
    assert [f.id for f in flights_of(asha.id)] == [uuid.UUID(added["id"])]
    assert client.delete(f"/flights/{added['id']}").status_code == 204
    assert flights_of(asha.id, hidden=True) == []


def test_the_users_changes_survive_a_sync(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    upload_ticket(monkeypatch, client, FAMILY_TICKET)
    outbound, back = flights_of(asha.id)
    changed = client.patch(
        f"/flights/{outbound.id}", json={"cabin": "Business", "flight_date": "2027-01-15"}
    )
    assert changed.status_code == 200, changed.text
    assert client.delete(f"/flights/{back.id}").status_code == 204

    sync(asha.id)
    [kept] = flights_of(asha.id)
    assert (kept.id, kept.cabin, kept.flight_date) == (
        outbound.id,
        "Business",
        dt.date(2027, 1, 15),
    )
    [hidden] = [f for f in flights_of(asha.id, hidden=True) if f.excluded]
    assert hidden.id == back.id  # removed by the user: never back
    assert [f["id"] for f in client.get("/flights").json()["flights"]] == [str(outbound.id)]


def edit_form(flight: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """The whole edit form, as the travel page sends it (`flightBody`), with `changes`."""
    body = {
        name: flight[name]
        for name in (
            "mode",
            "city",
            "flight_date",
            "departure_time",
            "origin",
            "destination",
            "airline",
            "flight_number",
            "booking_reference",
            "cabin",
            "passengers",
            "amount",
            "currency",
        )
    }
    return {**body, **changes}


def test_editing_a_journey_keeps_its_aed_amount_and_invoice_unless_the_price_changes(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    upload_ticket(monkeypatch, client, FAMILY_TICKET)
    outbound, _ = flights_of(asha.id)
    with user_session(asha.id) as db:  # its share of the invoice, at the invoice date's rate
        row = db.get(Flight, outbound.id)
        assert row is not None
        row.amount_aed = D("3160.00")
        db.commit()
    shown = next(f for f in client.get("/flights").json()["flights"] if f["id"] == str(outbound.id))

    seat = client.patch(f"/flights/{outbound.id}", json=edit_form(shown, cabin="Business"))
    assert seat.status_code == 200, seat.text
    [after, _] = flights_of(asha.id)
    assert (after.cabin, after.amount_aed, after.fx_rate) == (
        "Business",
        D("3160.00"),
        outbound.fx_rate,
    )
    assert after.invoice_id == outbound.invoice_id is not None

    price = client.patch(f"/flights/{outbound.id}", json=edit_form(shown, amount="3000.00"))
    assert price.status_code == 200, price.text
    [repriced, _] = flights_of(asha.id)
    assert (repriced.amount, repriced.amount_aed, repriced.invoice_id) == (
        D("3000.00"),
        D("3000.00"),
        None,
    )


def test_a_bad_flight_is_refused(asha: User, client: TestClient) -> None:
    for body, message in (
        ({"origin": "DXB", "destination": "BOM"}, "Enter the date of the flight."),
        ({"flight_date": "2024-01-01", "origin": "DXB"}, "flight number"),
        ({"flight_date": "2024-01-01", "flight_number": "hello"}, "flight number"),
        ({"flight_date": "2024-01-01", "flight_number": "EK1", "amount": "10.00"}, "together"),
    ):
        response = client.post("/flights", json=body)
        assert response.status_code == 422, body
        assert message in response.text


def test_another_users_flight_is_a_404(db: Session, asha: User, client: TestClient) -> None:
    ben = make_user(db, email="ben@example.com", name="Ben")
    theirs = make_flight_for(ben.id)
    assert client.get("/flights").json()["flights"] == []
    assert client.patch(f"/flights/{theirs}", json={"cabin": "First"}).status_code == 404
    assert client.delete(f"/flights/{theirs}").status_code == 404


# --- The airline emails search -------------------------------------------------------------------


def test_the_airline_emails_search_starts_in_2017_whatever_the_range() -> None:
    today = dt.date(2026, 12, 26)
    for date_range in ("12m", "all"):
        query = build_query("airline_emails", date_range, None, today)
        assert query.endswith(" after:2017/01/01")
        assert '"boarding pass"' in query and "goindigo.in" in query
    assert build_query("travel", "12m", None, today).endswith(" after:2025/12/26")


def test_the_airline_emails_search_is_offered_with_its_start(client: TestClient) -> None:
    presets = client.get("/mail/presets").json()["presets"]
    airline = next(p for p in presets if p["key"] == "airline_emails")
    assert airline == {
        "key": "airline_emails",
        "label": "Airline emails since 2017",
        "since": "2017-01-01",
    }


def test_boarding_passes_are_ticked_only_in_the_airline_search() -> None:
    boarding = {"kind": "boarding_pass", "amount": None}
    itinerary = {"kind": "flight_booking", "amount": None}
    assert default_tick(boarding, []) is False
    assert default_tick(itinerary, []) is False
    assert default_tick(boarding, [], flights=True) is True
    assert default_tick(itinerary, [], flights=True) is True
    assert default_tick({"kind": "promotion"}, [], flights=True) is False


# --- Who can see flights -------------------------------------------------------------------------


def make_flight(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    flight = Flight(
        user_id=user_id,
        flight_date=dt.date(2024, 3, 12),
        flight_number="EK500",
        match_key="2024-03-12|EK500",
        source="user",
    )
    db.add(flight)
    db.flush()
    return flight.id


def make_link(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    document = Document(
        user_id=user_id,
        source_channel="upload",
        original_filename="boarding.jpg",
        mime="image/jpeg",
        size_bytes=1,
        sha256=uuid.uuid4().hex * 2,
        status="processed",
    )
    db.add(document)
    db.flush()
    link = FlightDocument(
        user_id=user_id, flight_id=make_flight(db, user_id), document_id=document.id
    )
    db.add(link)
    db.flush()
    return link.id


def test_flights_are_isolated(clean_state: None) -> None:
    assert_isolated("flights", make_flight)


def test_flight_documents_are_isolated(clean_state: None) -> None:
    assert_isolated("flight_documents", make_link)


def test_the_admins_view_as_cant_read_flights(db: Session, asha: User) -> None:
    flight_id = make_flight_for(asha.id)
    admin = make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)
    with signed_in(admin.email) as admin_client:
        assert admin_client.get("/flights").json()["flights"] == []  # the admin's own: none
        started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
        assert started.status_code == 200, started.text
        assert admin_client.get("/flights").status_code == 403
        assert admin_client.delete(f"/flights/{flight_id}").status_code == 403


def make_flight_for(user_id: uuid.UUID) -> uuid.UUID:
    with user_session(user_id) as db:
        flight_id = make_flight(db, user_id)
        db.commit()
        return flight_id


def test_the_family_ticket_fixture_is_a_ticket_for_two() -> None:
    fields = extract_fixture(FAMILY_TICKET)["category_fields"]
    assert len(fields["passengers"]) == 2 and len(fields["segments"]) == 2

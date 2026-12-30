"""Travel: trains, buses and cabs (S-34.35).

The legs of a train or bus booking and each cab receipt are journeys next to the flights, with
their mode, places and share of the price; a ride app's receipt read before this story is a cab
ride by its merchant alone; the mode filter and counts; adding one by hand; and the flights'
own rules untouched. Answers come from recorded fixtures; no test calls an AI service.
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from sqlalchemy import func, select

from app.config import get_settings
from app.db import user_session
from app.extraction.schema import CATEGORY_VERSIONS, load_category
from app.flights.sync import is_ride_app, match_key
from app.ledger import SPEND_LEDGER
from app.llm.schema_adapter import to_strict
from app.models import Flight, Invoice, User
from app.pipeline.travel_record import PROMPT_VERSION, load_prompt
from app.pipeline.triage import PROMPT_VERSION as TRIAGE_VERSION
from app.pipeline.triage import load_prompt as load_triage
from app.trips.places import place
from tests.pipeline_helpers import (
    extract_fixture,
    fake_extract,
    fake_triage,
    triage_fixture,
    upload,
)
from tests.test_flights import (  # noqa: F401 - fixtures
    FAMILY_TICKET,
    asha,
    client,
    documents_of,
    flights_of,
    image,
    named,
    sync,
    upload_record,
    upload_ticket,
)
from tests.test_travel import seeded  # noqa: F401 - fixture

D = Decimal
SCHEMAS = get_settings().schemas_path
TRAIN, BUS, CAB = "irctc_train_ticket_in", "redbus_bus_ticket_in", "uber_ride_ae"


def upload_bill(
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,  # noqa: F811
    answer: str | dict[str, Any],
    **triage: Any,
) -> uuid.UUID:
    """A travel bill that isn't a flight ticket: a receipt read under the travel category."""
    kind = {"doc_kind": "receipt", "merchant_name": None, "country": "IN", "currency": "INR"}
    fake_triage(monkeypatch, {**triage_fixture("flight_ticket"), **kind, **triage})
    fake_extract(monkeypatch, answer)
    return upload(client, image())


def spend_rows(user_id: uuid.UUID) -> int:
    with user_session(user_id) as db:
        rows = select(func.count()).select_from(SPEND_LEDGER)
        return db.scalar(rows.where(SPEND_LEDGER.c.user_id == user_id)) or 0


# --- Places, names and versions ------------------------------------------------------------------


def test_a_station_code_or_a_printed_place_is_its_city() -> None:
    delhi, pune = place("NDLS", "IN"), place("PUNE", "IN")
    assert delhi is not None and (delhi.city, delhi.country) == ("Delhi", "IN")
    assert pune is not None and pune.city == "Pune"
    for printed, country, city in (
        ("New Delhi (NDLS)", "IN", "Delhi"),
        ("Mumbai Central", "IN", "Mumbai"),
        ("Bangalore", "IN", "Bengaluru"),
        ("Dubai - Al Ghubaiba Bus Station", "AE", "Dubai"),
        ("Kempegowda Bus Station, Bengaluru", "IN", "Bengaluru"),
        ("Goa", "IN", "Panaji"),
    ):
        found = place(printed, country)
        assert found is not None and found.city == city, printed
    london = place("London")
    assert london is not None and london.country == "GB"  # the largest of that name
    assert place("JP", "AE") is None  # station codes are India's
    assert place("Nowhere at all") is None and place(None) is None


def test_a_ride_app_is_known_by_its_name_and_its_food_arm_is_not() -> None:
    for name in ("Uber", "UBER INDIA SYSTEMS PVT LTD", "Careem Networks FZ LLC", "Ola Cabs"):
        assert is_ride_app(name), name
    for other in ("Uber Eats", "Careem Food", "Ola Electric", "Carrefour", "", None):
        assert not is_ride_app(other), other


def test_a_journey_is_told_by_its_mode_day_and_route_and_a_flight_as_before() -> None:
    day = dt.date(2026, 12, 5)
    assert match_key(day, "12802", "NDLS", "BBS", "train") == "2026-12-05|train|NDLS>BBS"
    assert match_key(day, "EK1", "DXB", "LHR") == "2026-12-05|EK1"
    assert match_key(day, None, "DXB", "LHR") == "2026-12-05|DXB>LHR"


def test_the_new_versions_are_in_use_and_valid() -> None:
    assert CATEGORY_VERSIONS["travel"] == 4
    layer = load_category(SCHEMAS, "travel")
    Draft202012Validator.check_schema(layer)
    assert '"cab"' in str(layer).replace("'", '"')
    assert TRIAGE_VERSION == "triage/v9" and "ride app" in load_triage(SCHEMAS).system
    assert PROMPT_VERSION == "travel_record/v2"
    prompt = load_prompt(SCHEMAS)
    strict = to_strict(prompt.schema)
    segment = strict["properties"]["segments"]["items"]
    assert "mode" in segment["required"] and "train" in prompt.system


# --- Trains and buses ----------------------------------------------------------------------------


def test_a_train_ticket_for_two_with_two_legs_gives_two_train_journeys(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    document_id = upload_bill(monkeypatch, client, TRAIN)
    out, back = flights_of(asha.id)

    assert (out.mode, out.flight_date, out.origin, out.destination) == (
        "train",
        dt.date(2026, 12, 5),
        "NDLS",
        "BBS",
    )
    assert (back.mode, back.origin, back.destination) == ("train", "BBS", "NDLS")
    assert (out.flight_number, out.cabin, out.airline) == ("12802", "3A", "Indian Railways")
    assert out.match_key == "2026-12-05|train|NDLS>BBS"
    for leg in (out, back):
        assert leg.passengers == ["ASHA EXAMPLE", "RAVI EXAMPLE"]
        assert leg.currency == "INR" and leg.invoice_id is not None
        assert documents_of(asha.id, leg.id) == {document_id}
    # The price is shared to the cent: the last leg takes the odd one.
    assert (out.amount, back.amount) == (D("1172.50"), D("1172.51"))

    body = client.get("/flights").json()
    first = body["flights"][-1]
    assert first["mode"] == "train"
    assert named(first["origin_place"]) == {"code": "NDLS", "label": "Delhi", "country": "IN"}
    assert first["destination_place"]["label"] == "Bhubaneswar"
    assert 1200 < first["distance_km"] < 1350  # the straight line
    assert first["people"] == ["Asha Example", "Ravi Example"]
    assert body["totals"]["by_mode"] == {"train": 2}
    assert body["totals"]["airlines"] == 0 and body["options"]["airlines"] == []


def test_a_bus_ticket_gives_a_bus_journey_between_its_cities(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    upload_bill(monkeypatch, client, BUS)
    [bus] = flights_of(asha.id)
    assert (bus.mode, bus.origin, bus.destination) == ("bus", "Bengaluru", "Hyderabad")
    assert (bus.airline, bus.flight_number, bus.amount) == ("VRL Travels", None, D("1450.00"))

    [row] = client.get("/flights").json()["flights"]
    assert named(row["origin_place"]) == {"code": None, "label": "Bengaluru", "country": "IN"}
    assert row["destination_place"]["country"] == "IN" and 450 < row["distance_km"] < 550


def test_a_train_ticket_with_no_fare_is_a_journey_and_no_spend(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    upload_record(monkeypatch, client, "irctc_ticket_no_fare")
    [train] = flights_of(asha.id)
    assert (train.mode, train.origin, train.destination) == ("train", "CSMT", "PUNE")
    assert (train.flight_number, train.amount, train.invoice_id) == ("12127", None, None)
    assert spend_rows(asha.id) == 0


def test_a_ticket_and_its_no_fare_copy_are_one_journey(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    ticket = upload_bill(monkeypatch, client, TRAIN)
    copy = upload_record(
        monkeypatch,
        client,
        {
            "booking_reference": "4512367890",
            "supplier_references": None,
            "passengers": ["ASHA EXAMPLE"],
            "segments": [
                {
                    "mode": "train",
                    "origin": "NDLS",
                    "destination": "BBS",
                    "departure_date": "2026-12-05",
                    "departure_time": None,
                    "arrival_date": None,
                    "airline": None,
                    "flight_number": "12802",
                    "cabin": None,
                    "pnr": None,
                }
            ],
        },
    )
    out, back = flights_of(asha.id)
    assert documents_of(asha.id, out.id) == {ticket, copy}
    assert documents_of(asha.id, back.id) == {ticket}
    assert out.amount == D("1172.50")  # the ticket's price stays


# --- Cabs ----------------------------------------------------------------------------------------


def test_a_cab_receipt_is_one_ride_in_its_city_and_no_extra_spend(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    document_id = upload_bill(monkeypatch, client, CAB, country="AE", currency="AED")
    spend = spend_rows(asha.id)
    assert spend > 0  # the receipt is the spend

    [ride] = flights_of(asha.id)
    assert (ride.mode, ride.city, ride.airline) == ("cab", "Dubai", "Uber")
    assert (ride.origin, ride.destination) == (
        "Dubai Marina Mall",
        "Dubai International Airport Terminal 3",
    )
    assert (ride.flight_date, ride.departure_time) == (dt.date(2026, 11, 18), "21:10")
    assert (ride.amount, ride.currency, ride.amount_aed) == (D("38.50"), "AED", D("38.50"))
    assert ride.passengers == [] and documents_of(asha.id, ride.id) == {document_id}

    sync(asha.id)
    assert spend_rows(asha.id) == spend  # a ride is never spend of its own

    body = client.get("/flights").json()
    [row] = body["flights"]
    assert named(row["city_place"]) == {"code": None, "label": "Dubai", "country": "AE"}
    assert row["origin_place"]["label"] == "Dubai Marina Mall"
    assert row["distance_km"] is None
    assert body["totals"]["countries"] == 1 and body["options"]["countries"] == ["AE"]
    assert body["totals"]["distance_km"] == 0


def test_a_ride_apps_receipt_read_before_is_a_cab_ride_by_its_merchant(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    plain = {k: v for k, v in extract_fixture(CAB).items() if k != "category_fields"}
    upload_bill(monkeypatch, client, plain, country="AE", currency="AED", category="other")
    [ride] = flights_of(asha.id)
    assert (ride.mode, ride.airline, ride.city) == ("cab", "Uber", None)
    assert (ride.origin, ride.destination, ride.amount) == (None, None, D("38.50"))
    [row] = client.get("/flights").json()["flights"]
    assert named(row["city_place"]) == {"code": None, "label": None, "country": "AE"}

    # Its food arm, and a restaurant bill from the app, are not rides.
    for merchant, category in (("Uber Eats", "other"), ("Uber", "restaurant")):
        food = {**plain, "merchant": merchant, "invoice_no": f"F-{merchant}-{category}"}
        upload_bill(monkeypatch, client, food, country="AE", currency="AED", category=category)
    assert len(flights_of(asha.id)) == 1


def test_two_rides_on_one_day_are_two_rows(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    plain = {k: v for k, v in extract_fixture(CAB).items() if k != "category_fields"}
    for number in ("UBR-1", "UBR-2"):
        upload_bill(
            monkeypatch,
            client,
            {**plain, "invoice_no": number},
            country="AE",
            currency="AED",
            category="other",
        )
    assert [f.mode for f in flights_of(asha.id)] == ["cab", "cab"]


# --- Together ------------------------------------------------------------------------------------


def test_syncing_twice_changes_nothing_and_flights_are_untouched(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    upload_ticket(monkeypatch, client, FAMILY_TICKET)
    upload_bill(monkeypatch, client, TRAIN)
    upload_bill(monkeypatch, client, BUS)
    upload_bill(monkeypatch, client, CAB, country="AE", currency="AED")

    def snapshot() -> list[tuple[Any, ...]]:
        return [
            (f.id, f.mode, f.match_key, f.origin, f.destination, f.amount, f.updated_at)
            for f in flights_of(asha.id)
        ]

    before = snapshot()
    sync(asha.id)
    sync(asha.id)
    assert snapshot() == before
    flights = [f for f in flights_of(asha.id) if f.mode == "flight"]
    assert [(f.flight_number, f.match_key) for f in flights] == [
        ("EK1", "2027-01-14|EK1"),
        ("EK2", "2027-01-28|EK2"),
    ]
    assert {f.amount for f in flights} == {D("3165.00")}


def test_the_mode_filter_narrows_the_list_and_the_totals(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    upload_ticket(monkeypatch, client, FAMILY_TICKET)
    upload_bill(monkeypatch, client, TRAIN)
    upload_bill(monkeypatch, client, BUS)
    upload_bill(monkeypatch, client, CAB, country="AE", currency="AED")

    body = client.get("/flights").json()
    assert body["totals"]["flights"] == 6
    assert body["totals"]["by_mode"] == {"flight": 2, "train": 2, "bus": 1, "cab": 1}
    assert body["totals"]["airlines"] == 1 and body["options"]["airlines"] == ["Emirates"]
    assert body["options"]["modes"] == ["flight", "train", "bus", "cab"]

    trains = client.get("/flights", params={"mode": "train"}).json()
    assert [f["mode"] for f in trains["flights"]] == ["train", "train"]
    assert trains["totals"]["flights"] == 2 and trains["totals"]["by_mode"] == {"train": 2}
    assert trains["totals"]["countries"] == 1
    assert trains["options"]["modes"] == ["flight", "train", "bus", "cab"]  # from every journey
    assert trains["years"] == [{"year": 2026, "flights": 2}]
    cabs = client.get("/flights", params={"mode": "cab", "country": "ae"}).json()
    assert cabs["totals"]["flights"] == 1
    assert client.get("/flights", params={"mode": "boat"}).status_code == 422


def test_a_journey_added_by_hand_keeps_its_mode(asha: User, client: TestClient) -> None:  # noqa: F811
    train = client.post(
        "/flights",
        json={
            "mode": "train",
            "flight_date": "2025-03-01",
            "origin": "NDLS",
            "destination": "Jaipur",
            "flight_number": "12015",
            "airline": "Indian Railways",
        },
    )
    assert train.status_code == 201, train.text
    body = train.json()
    assert (body["mode"], body["flight_number"], body["source"]) == ("train", "12015", "user")
    assert body["destination_place"]["label"] == "Jaipur" and body["distance_km"] > 200

    cab = client.post(
        "/flights",
        json={"mode": "cab", "flight_date": "2025-03-02", "city": "Jaipur", "airline": "Ola"},
    )
    assert cab.status_code == 201, cab.text
    assert named(cab.json()["city_place"]) == {"code": None, "label": "Jaipur", "country": "IN"}
    bare = client.post("/flights", json={"mode": "cab", "flight_date": "2025-03-03"})
    assert bare.status_code == 201  # a receipt may print only the fare
    assert client.delete(f"/flights/{bare.json()['id']}").status_code == 204

    sync(asha.id)  # a sync keeps what the user added
    assert [f.mode for f in flights_of(asha.id)] == ["train", "cab"]

    changed = client.patch(f"/flights/{body['id']}", json={"mode": "bus", "flight_number": None})
    assert changed.status_code == 200 and changed.json()["mode"] == "bus"
    with user_session(asha.id) as db:
        row = db.get_one(Flight, uuid.UUID(body["id"]))
        assert row.match_key == "2025-03-01|bus|NDLS>Jaipur"
        assert db.scalar(select(func.count()).select_from(Invoice)) == 0


def test_a_bad_journey_is_refused(asha: User, client: TestClient) -> None:  # noqa: F811
    for body, message in (
        ({"mode": "train", "flight_date": "2025-03-01", "origin": "NDLS"}, "from and to"),
        ({"mode": "bus", "flight_date": "2025-03-01", "flight_number": "12"}, "from and to"),
        ({"mode": "flight", "flight_date": "2025-03-01", "flight_number": "hello"}, "EK 501"),
        ({"mode": "boat", "flight_date": "2025-03-01"}, "mode"),
    ):
        response = client.post("/flights", json=body)
        assert response.status_code == 422, body
        assert message in response.text, body

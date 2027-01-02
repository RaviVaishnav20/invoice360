"""Trips (S-22.3): grouping, totals, the user's edits surviving regrouping, the API, isolation and
"view as". Rows are inserted directly; no pipeline or AI service is involved. The last test seeds
the demo data (acceptance: "Mumbai, 14-17 Jan" with the flight, the hotel and local spend).
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from itertools import pairwise
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import demo
from app.db import user_session
from app.documents.service import delete_document
from app.main import app
from app.models import Document, DocumentStatus, Invoice, Trip, TripItem, TripRole, User
from app.overview import service as overview
from app.storage import get_storage
from app.trips import grouping
from app.trips.grouping import Anchor, Window, anchor_of, cluster, place
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.test_demo import TODAY as DEMO_TODAY
from tests.test_demo import categories as categories
from tests.test_subscriptions import category_id, charge
from tests.test_view_as import (  # noqa: F401 - fixtures
    _CTES,
    _RELATION,
    admin,
    admin_client,
    inr_display,
    statements,
)

TODAY = dt.date(2026, 12, 15)
DEMO_PASSWORD = "demo password for tests"  # noqa: S105 - test value
TRAVEL = "travel"


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview, "today", lambda *_: TODAY)


@pytest.fixture
def asha(db: Session, categories: None) -> User:
    user = make_user(db)
    with user_session(user.id) as scoped:
        found = scoped.get(User, user.id)
        assert found is not None
        found.home_country = "AE"
        scoped.commit()
    return user


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def d(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


def flight(
    user_id: uuid.UUID,
    route: list[tuple[str, str, str]],
    *,
    booked: str = "2026-10-01",
    total: str = "1290.00",
    shop: str = "flydubai",
    country: str = "AE",
    **kwargs: Any,
) -> uuid.UUID:
    """A ticket printing `route`: (origin, destination, departure date) per leg."""
    segments = [
        {"origin": o, "destination": dest, "departure_date": day, "arrival_date": day}
        for o, dest, day in route
    ]
    invoice_id = charge(
        user_id,
        d(booked),
        shop,
        total,
        category=TRAVEL,
        doc_kind="flight_ticket",
        fields={"booking_type": "flight", "segments": segments},
        **kwargs,
    )
    if country != "AE":
        set_country(invoice_id, user_id, country)
    return invoice_id


def hotel(
    user_id: uuid.UUID,
    check_in: str,
    check_out: str,
    *,
    city: str = "Mumbai",
    total: str = "27000.00",
    aed: str = "1147.50",
    booked: str = "2026-10-05",
    **kwargs: Any,
) -> uuid.UUID:
    invoice_id = charge(
        user_id,
        d(booked),
        "Trident",
        total,
        currency="INR",
        aed=aed,
        category=TRAVEL,
        doc_kind="hotel_booking",
        fields={
            "booking_type": "hotel",
            "hotel_city": city,
            "check_in": check_in,
            "check_out": check_out,
        },
        **kwargs,
    )
    set_country(invoice_id, user_id, "IN")
    return invoice_id


def set_country(invoice_id: uuid.UUID, user_id: uuid.UUID, country: str) -> None:
    with user_session(user_id) as db:
        invoice = db.get(Invoice, invoice_id)
        assert invoice is not None
        invoice.country = country
        db.commit()


def local(
    user_id: uuid.UUID,
    on: str,
    shop: str,
    total: str,
    *,
    country: str = "IN",
    currency: str = "INR",
    aed: str | None = None,
    **kwargs: Any,
) -> uuid.UUID:
    invoice_id = charge(user_id, d(on), shop, total, currency=currency, aed=aed, **kwargs)
    set_country(invoice_id, user_id, country)
    return invoice_id


def regroup(user_id: uuid.UUID) -> None:
    grouping.regroup(user_id)


def trips_of(user_id: uuid.UUID) -> list[tuple[Trip, dict[uuid.UUID, TripItem]]]:
    with user_session(user_id) as db:
        trips = db.scalars(select(Trip).order_by(Trip.start_date)).all()
        rows = db.scalars(select(TripItem)).all()
        db.expunge_all()
    return [
        (t, {r.invoice_id: r for r in rows if r.trip_id == t.id and r.invoice_id is not None})
        for t in trips
    ]


def listed(client: TestClient) -> list[dict[str, Any]]:
    response = client.get("/trips")
    assert response.status_code == 200, response.text
    trips: list[dict[str, Any]] = response.json()["trips"]
    return trips


def mumbai(user_id: uuid.UUID) -> dict[str, uuid.UUID]:
    """A Mumbai trip from 14 to 17 Jan 2026: ticket, hotel, a ride, a dinner, and things that stay
    out (a grocery run at home on the day they fly, a bill)."""
    return {
        "flight": flight(
            user_id,
            [("DXB", "BOM", "2026-01-14"), ("BOM", "DXB", "2026-01-17")],
            booked="2025-12-24",
        ),
        "hotel": hotel(user_id, "2026-01-14", "2026-01-17", booked="2025-12-31"),
        "ride": local(
            user_id,
            "2026-01-15",
            "Uber",
            "450.00",
            aed="19.13",
            line_category=category_id("Fuel and transport"),
        ),
        "dinner": local(
            user_id, "2026-01-16", "Saravana Bhavan", "1200.00", aed="51.00", category="restaurant"
        ),
        "home_groceries": local(
            user_id, "2026-01-14", "Carrefour", "210.00", country="AE", currency="AED"
        ),
        "after": local(user_id, "2026-01-19", "Haldiram's", "300.00", aed="12.75"),
    }


# --- Reading tickets and hotels ------------------------------------------------------------------


def test_airport_codes_become_cities() -> None:
    assert place("BOM") == ("Mumbai", "IN")
    assert place("cdg") == ("Paris", "FR")
    assert place("XQZ") == ("XQZ", None)  # unknown code: shown as printed
    assert place("NEW DELHI") == ("New Delhi", None)
    assert place("  ") == (None, None)


def _ticket(fields: dict[str, Any], doc_kind: str = "flight_ticket") -> Invoice:
    return Invoice(id=uuid.uuid4(), doc_kind=doc_kind, extras={"category_fields": fields})


def _leg(o: str, dest: str, day: str) -> dict[str, str]:
    return {"origin": o, "destination": dest, "departure_date": day}


def test_a_return_ticket_gives_its_dates_and_where_the_stay_is() -> None:
    found = anchor_of(
        _ticket(
            {
                "segments": [
                    _leg("DXB", "DEL", "2026-03-01"),
                    _leg("DEL", "GOI", "2026-03-01"),
                    _leg("GOI", "DEL", "2026-03-08"),
                    _leg("DEL", "DXB", "2026-03-08"),
                ]
            }
        )
    )
    assert found is not None
    assert found.window == Window(d("2026-03-01"), d("2026-03-08"))
    assert (found.city, found.country, found.role) == ("Goa", "IN", TripRole.FLIGHT)


def test_a_one_way_ticket_goes_to_its_last_arrival() -> None:
    found = anchor_of(
        _ticket({"segments": [_leg("DXB", "DOH", "2026-03-01"), _leg("DOH", "LHR", "2026-03-01")]})
    )
    assert found is not None and found.city == "London"
    assert found.window == Window(d("2026-03-01"), d("2026-03-01"))


def test_a_hotel_gives_its_stay_and_city() -> None:
    invoice = _ticket(
        {
            "booking_type": "hotel",
            "check_in": "2026-01-14",
            "check_out": "2026-01-17",
            "hotel_city": "MUMBAI",
        },
        doc_kind="hotel_booking",
    )
    invoice.country = "IN"
    found = anchor_of(invoice)
    assert found is not None
    assert (found.role, found.city, found.country) == (TripRole.HOTEL, "Mumbai", "IN")
    assert found.window == Window(d("2026-01-14"), d("2026-01-17"))


def test_bookings_without_dates_are_no_anchor() -> None:
    assert anchor_of(_ticket({"segments": [{"origin": "DXB", "destination": "BOM"}]})) is None
    assert anchor_of(_ticket({"booking_type": "hotel"}, doc_kind="hotel_booking")) is None
    assert anchor_of(_ticket({"segments": "not a list", "check_in": "14/01/2026"})) is None


def test_bookings_a_day_apart_are_one_trip() -> None:
    def a(start: str, end: str) -> Anchor:
        return Anchor(uuid.uuid4(), TripRole.FLIGHT, Window(d(start), d(end)), None, None)

    groups = cluster(
        [
            a("2026-01-14", "2026-01-17"),
            a("2026-01-18", "2026-01-20"),
            a("2026-01-22", "2026-01-23"),
        ]
    )
    assert [(g.window.start.day, g.window.end.day) for g in groups] == [(14, 20), (22, 23)]


# --- Grouping ------------------------------------------------------------------------------------


def test_flight_hotel_and_local_spend_make_one_trip(client: TestClient, asha: User) -> None:
    ids = mumbai(asha.id)
    regroup(asha.id)

    [(trip, items)] = trips_of(asha.id)
    assert (trip.destination, trip.destination_country) == ("Mumbai", "IN")
    assert (trip.start_date, trip.end_date) == (d("2026-01-14"), d("2026-01-17"))
    assert {k for k, v in ids.items() if v in items} == {"flight", "hotel", "ride", "dinner"}
    assert items[ids["hotel"]].role == "hotel"
    assert items[ids["flight"]].role == "flight"
    assert items[ids["ride"]].role == "local"

    [body] = listed(client)
    assert body["name"] is None and body["destination"] == "Mumbai"
    assert (body["start_date"], body["end_date"]) == ("2026-01-14", "2026-01-17")
    assert body["flights"]["aed"] == "1290.00"
    assert body["hotel"]["aed"] == "1147.50"
    assert body["local"]["aed"] == "70.13"
    assert body["total"]["aed"] == "2507.63"
    assert body["items"] == 4


def test_on_a_domestic_trip_only_rides_and_meals_join(client: TestClient, asha: User) -> None:
    flight(asha.id, [("DXB", "AUH", "2026-02-10"), ("AUH", "DXB", "2026-02-12")])
    meal = local(
        asha.id,
        "2026-02-11",
        "Al Mallah",
        "60.00",
        country="AE",
        currency="AED",
        category="restaurant",
    )
    groceries = local(asha.id, "2026-02-11", "Spinneys", "180.00", country="AE", currency="AED")
    regroup(asha.id)
    [(trip, items)] = trips_of(asha.id)
    assert trip.destination == "Abu Dhabi"
    assert meal in items and groceries not in items


def test_spend_in_another_currency_joins_a_trip_abroad(asha: User) -> None:
    flight(asha.id, [("DXB", "XQZ", "2026-02-10"), ("XQZ", "DXB", "2026-02-12")])
    usd = local(
        asha.id, "2026-02-11", "Some shop", "40.00", country="US", currency="USD", aed="146.90"
    )
    aed_home = local(asha.id, "2026-02-11", "Spinneys", "180.00", country="AE", currency="AED")
    regroup(asha.id)
    [(trip, items)] = trips_of(asha.id)
    assert trip.destination == "XQZ" and trip.destination_country is None
    assert usd in items and aed_home not in items


def test_bills_paid_from_anywhere_never_join(asha: User) -> None:
    mumbai(asha.id)
    dropbox = local(
        asha.id,
        "2026-01-15",
        "Dropbox",
        "11.99",
        country="US",
        currency="USD",
        aed="44.03",
        line_category=category_id("Subscriptions"),
    )
    netflix = local(
        asha.id, "2026-01-15", "Netflix", "649.00", aed="27.58", category="subscription"
    )
    order = local(asha.id, "2026-01-16", "Amazon.in", "999.00", aed="42.46", category="ecommerce")
    regroup(asha.id)
    [(_, items)] = trips_of(asha.id)
    assert not {dropbox, netflix, order} & set(items)


def test_home_is_where_most_invoices_are_when_not_set(db: Session, categories: None) -> None:
    ben = make_user(db, email="ben@example.com", name="Ben")
    for day in ("2026-02-01", "2026-02-03", "2026-02-05"):
        local(ben.id, day, "DMart", "500.00", aed="21.25")  # India
    flight(ben.id, [("BOM", "DEL", "2026-03-01"), ("DEL", "BOM", "2026-03-03")], country="IN")
    shop = local(ben.id, "2026-03-02", "Big Bazaar", "900.00", aed="38.25")
    regroup(ben.id)
    [(trip, items)] = trips_of(ben.id)
    assert trip.destination == "Delhi"
    assert shop not in items  # a domestic trip: groceries stay out


def test_a_refund_follows_what_it_refunds(client: TestClient, asha: User) -> None:
    ids = mumbai(asha.id)
    refund = charge(
        asha.id,
        d("2026-01-20"),
        "Trident",
        "-4500.00",
        currency="INR",
        aed="-191.25",
        doc_kind="refund",
        category=TRAVEL,
    )
    with user_session(asha.id) as db:
        row = db.get(Invoice, refund)
        assert row is not None
        row.linked_invoice_id = ids["hotel"]
        db.commit()
    regroup(asha.id)
    [(_, items)] = trips_of(asha.id)
    assert items[refund].role == "hotel"
    [body] = listed(client)
    assert body["hotel"]["aed"] == "956.25"


def test_documents_that_dont_count_stay_out(asha: User) -> None:
    ids = mumbai(asha.id)
    copy = hotel(asha.id, "2026-01-14", "2026-01-17")
    failed = local(
        asha.id, "2026-01-15", "Uber", "300.00", aed="12.75", status=DocumentStatus.FAILED
    )
    with user_session(asha.id) as db:
        row = db.get(Invoice, copy)
        assert row is not None
        row.counts_in_totals = False  # the booking's other document (S-22.2)
        row.linked_invoice_id = ids["hotel"]
        db.commit()
    regroup(asha.id)
    [(_, items)] = trips_of(asha.id)
    assert copy not in items and failed not in items


def test_two_trips_stay_apart(asha: User) -> None:
    mumbai(asha.id)
    flight(asha.id, [("DXB", "CDG", "2026-06-01"), ("CDG", "DXB", "2026-06-06")], shop="Emirates")
    regroup(asha.id)
    assert [t.destination for t, _ in trips_of(asha.id)] == ["Mumbai", "Paris"]


def test_grouping_twice_changes_nothing(asha: User) -> None:
    mumbai(asha.id)
    regroup(asha.id)
    before = [
        (t.id, t.start_date, sorted((r.invoice_id, r.role) for r in i.values()))
        for t, i in trips_of(asha.id)
    ]
    regroup(asha.id)
    after = [
        (t.id, t.start_date, sorted((r.invoice_id, r.role) for r in i.values()))
        for t, i in trips_of(asha.id)
    ]
    assert before == after


def test_a_later_document_joins_the_same_trip(asha: User) -> None:
    ids = mumbai(asha.id)
    regroup(asha.id)
    [(trip, _)] = trips_of(asha.id)
    late = local(asha.id, "2026-01-17", "Starbucks", "400.00", aed="17.00", category="restaurant")
    regroup(asha.id)
    [(again, items)] = trips_of(asha.id)
    assert again.id == trip.id and late in items and ids["flight"] in items


def test_deleting_a_document_updates_its_trip(asha: User) -> None:
    ids = mumbai(asha.id)
    regroup(asha.id)
    with user_session(asha.id) as db:
        invoice = db.get(Invoice, ids["hotel"])
        assert invoice is not None
        document = db.get(Document, invoice.document_id)
        assert document is not None
        delete_document(db, get_storage(), document)
    [(trip, items)] = trips_of(asha.id)
    assert ids["hotel"] not in items and trip.destination == "Mumbai"  # from the ticket now
    with user_session(asha.id) as db:
        invoice = db.get(Invoice, ids["flight"])
        assert invoice is not None
        document = db.get(Document, invoice.document_id)
        assert document is not None
        delete_document(db, get_storage(), document)
    assert trips_of(asha.id) == []


# --- The user's edits ----------------------------------------------------------------------------


def test_rename_and_reset(client: TestClient, asha: User) -> None:
    mumbai(asha.id)
    regroup(asha.id)
    [trip] = listed(client)
    response = client.patch(f"/trips/{trip['id']}", json={"name": "  Diwali at home  "})
    assert response.status_code == 200, response.text
    assert response.json()["trip"]["name"] == "Diwali at home"
    regroup(asha.id)
    assert listed(client)[0]["name"] == "Diwali at home"
    client.patch(f"/trips/{trip['id']}", json={"name": ""})
    assert listed(client)[0]["name"] is None
    too_long = client.patch(f"/trips/{trip['id']}", json={"name": "x" * 201})
    assert too_long.status_code == 422


def test_a_removed_item_stays_out(client: TestClient, asha: User) -> None:
    ids = mumbai(asha.id)
    regroup(asha.id)
    [trip] = listed(client)
    response = client.delete(f"/trips/{trip['id']}/items/{ids['dinner']}")
    assert response.status_code == 204
    assert client.delete(f"/trips/{trip['id']}/items/{ids['dinner']}").status_code == 404
    regroup(asha.id)
    [body] = listed(client)
    assert body["local"]["aed"] == "19.13" and body["items"] == 3
    detail = client.get(f"/trips/{trip['id']}").json()
    removed = [i for i in detail["items"] if i["removed"]]
    assert [i["invoice_id"] for i in removed] == [str(ids["dinner"])]

    # Put back.
    back = client.post(f"/trips/{trip['id']}/items", json={"invoice_id": str(ids["dinner"])})
    assert back.status_code == 200, back.text
    assert listed(client)[0]["items"] == 4


def test_an_added_item_stays(client: TestClient, asha: User) -> None:
    ids = mumbai(asha.id)
    regroup(asha.id)
    [trip] = listed(client)
    response = client.post(f"/trips/{trip['id']}/items", json={"invoice_id": str(ids["after"])})
    assert response.status_code == 200, response.text
    regroup(asha.id)
    [(_, items)] = trips_of(asha.id)
    assert items[ids["after"]].source == "user" and items[ids["after"]].role == "local"
    status = client.get(f"/trips/for-invoice/{ids['after']}").json()
    assert status["trip"]["id"] == trip["id"] and status["removed"] is False
    nothing = client.get(f"/trips/for-invoice/{ids['home_groceries']}").json()
    assert nothing == {"trip": None, "removed": False}


def test_split_then_merge_survive_regrouping(client: TestClient, asha: User) -> None:
    ids = mumbai(asha.id)
    regroup(asha.id)
    [trip] = listed(client)
    split = client.post(f"/trips/{trip['id']}/split", json={"item_ids": [str(ids["hotel"])]})
    assert split.status_code == 200, split.text
    new = split.json()["trip"]
    assert new["hotel"]["aed"] == "1147.50" and new["destination"] == "Mumbai"
    regroup(asha.id)
    bodies = {t["id"]: t for t in listed(client)}
    assert set(bodies) == {trip["id"], new["id"]}
    assert bodies[trip["id"]]["hotel"]["aed"] == "0.00"
    assert bodies[new["id"]]["hotel"]["aed"] == "1147.50"

    merged = client.post("/trips/merge", json={"trip_ids": [new["id"], trip["id"]]})
    assert merged.status_code == 200, merged.text
    regroup(asha.id)
    [body] = listed(client)
    assert body["total"]["aed"] == "2507.63"
    late = local(
        asha.id,
        "2026-01-16",
        "Uber",
        "200.00",
        aed="8.50",
        line_category=category_id("Fuel and transport"),
    )
    regroup(asha.id)
    [(trip_row, items)] = trips_of(asha.id)
    assert trip_row.user_edited and late in items  # new spend still joins a merged trip


def test_bad_edits_are_refused(client: TestClient, asha: User) -> None:
    ids = mumbai(asha.id)
    regroup(asha.id)
    [trip] = listed(client)
    every = [str(i) for k, i in ids.items() if k in {"flight", "hotel", "ride", "dinner"}]
    assert client.post(f"/trips/{trip['id']}/split", json={"item_ids": every}).status_code == 400
    other = str(ids["home_groceries"])
    assert client.post(f"/trips/{trip['id']}/split", json={"item_ids": [other]}).status_code == 400
    assert (
        client.post("/trips/merge", json={"trip_ids": [trip["id"], trip["id"]]}).status_code == 400
    )
    unknown = str(uuid.uuid4())
    assert client.get(f"/trips/{unknown}").status_code == 404
    assert client.patch(f"/trips/{unknown}", json={"name": "x"}).status_code == 404
    item = client.post(f"/trips/{trip['id']}/items", json={"invoice_id": unknown})
    assert item.status_code == 404


# --- Isolation and "view as" ---------------------------------------------------------------------


def _make_trip(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    trip = Trip(user_id=user_id, start_date=d("2026-01-14"), end_date=d("2026-01-17"))
    db.add(trip)
    db.flush()
    return trip.id


def _make_trip_item(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    document = Document(
        user_id=user_id,
        source_channel="upload",
        original_filename="bill.pdf",
        mime="application/pdf",
        size_bytes=1,
        sha256=uuid.uuid4().hex * 2,
        status=DocumentStatus.PROCESSED,
    )
    db.add(document)
    db.flush()
    invoice = Invoice(user_id=user_id, document_id=document.id)
    db.add(invoice)
    db.flush()
    row = TripItem(
        user_id=user_id, trip_id=_make_trip(db, user_id), invoice_id=invoice.id, role="local"
    )
    db.add(row)
    db.flush()
    return row.id


def test_trips_are_isolated(clean_state: None) -> None:
    assert_isolated("trips", _make_trip)


def test_trip_items_are_isolated(clean_state: None) -> None:
    assert_isolated("trip_items", _make_trip_item)


def test_another_users_trips_never_show(client: TestClient, asha: User, db: Session) -> None:
    bob = make_user(db, email="bob@example.com", name="Bob")
    mumbai(bob.id)
    regroup(bob.id)
    [(bobs, _)] = trips_of(bob.id)
    assert listed(client) == []
    assert client.get(f"/trips/{bobs.id}").status_code == 404
    assert client.patch(f"/trips/{bobs.id}", json={"name": "mine"}).status_code == 404
    assert client.post(
        "/trips/merge", json={"trip_ids": [str(bobs.id), str(bobs.id)]}
    ).status_code in (404, 422)


def test_signed_out() -> None:
    with TestClient(app) as anonymous:
        assert anonymous.get("/trips").status_code == 401


@pytest.fixture
def viewing(admin_client: TestClient, asha: User) -> TestClient:  # noqa: F811
    response = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert response.status_code == 200, response.text
    return admin_client


def test_view_as_shows_the_same_trips_from_the_views(
    asha: User,
    categories: None,
    inr_display: None,  # noqa: F811
    client: TestClient,
    viewing: TestClient,
    statements: list[str],  # noqa: F811
) -> None:
    ids = mumbai(asha.id)
    regroup(asha.id)
    [trip] = listed(client)
    client.delete(f"/trips/{trip['id']}/items/{ids['dinner']}")

    own = client.get("/trips").json()
    own_detail = client.get(f"/trips/{trip['id']}").json()
    statements.clear()
    assert viewing.get("/trips").json() == own
    seen = viewing.get(f"/trips/{trip['id']}").json()
    # The views hold no taken-out items: the admin never sees them.
    assert seen["trip"] == own_detail["trip"]
    assert seen["items"] == [i for i in own_detail["items"] if not i["removed"]]
    assert viewing.get(f"/trips/for-invoice/{ids['flight']}").json()["trip"]["id"] == trip["id"]

    read = {name for s in statements for name in _RELATION.findall(s)}
    outside = read - _CTES - {"users"}
    assert outside and all(name.startswith("admin_spending_") for name in outside), outside

    assert viewing.patch(f"/trips/{trip['id']}", json={"name": "x"}).status_code == 403
    assert viewing.delete(f"/trips/{trip['id']}/items/{ids['ride']}").status_code == 403


# --- Demo data (acceptance) ----------------------------------------------------------------------


def test_demo_has_mumbai_14_to_17_jan_with_flight_hotel_and_local_spend(
    db: Session, categories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(overview, "today", lambda *_: DEMO_TODAY)
    demo.seed_demo(db, DEMO_PASSWORD, DEMO_TODAY)
    ae, india = demo.DEMO_USERS
    with signed_in(ae.email, DEMO_PASSWORD) as c:
        trips = {t["destination"]: t for t in listed(c)}
    assert set(trips) == {"Mumbai", "Paris"}
    trip = trips["Mumbai"]
    assert (trip["start_date"], trip["end_date"]) == ("2026-01-14", "2026-01-17")
    for part in ("flights", "hotel", "local"):
        assert Decimal(trip[part]["aed"]) > 0, part
    assert Decimal(trip["total"]["aed"]) == sum(
        Decimal(trip[p]["aed"]) for p in ("flights", "hotel", "local")
    )
    with signed_in(india.email, DEMO_PASSWORD) as c:
        [dubai] = listed(c)
    assert dubai["destination"] == "Dubai" and Decimal(dubai["local"]["aed"]) > 0


def test_demo_trip_days_fall_back_when_14_jan_is_not_in_the_year() -> None:
    def mumbai_first(today: dt.date) -> dt.date:
        return next(
            first for spec, first in demo.trip_days(demo.TRIPS["AE"], today) if spec.on is not None
        )

    assert mumbai_first(dt.date(2026, 12, 19)) == dt.date(2026, 1, 14)
    assert mumbai_first(dt.date(2027, 1, 18)) == dt.date(2027, 1, 14)
    # On 16 Jan this year's trip isn't over and last year's is outside the year.
    assert mumbai_first(dt.date(2027, 1, 16)) == dt.date(2027, 1, 16) - dt.timedelta(days=110)
    for today in (dt.date(2026, 8, 3), dt.date(2026, 5, 4)):  # Paris would fall on Mumbai
        placed = demo.trip_days(demo.TRIPS["AE"], today)
        ends = [(first, first + dt.timedelta(days=s.length - 1)) for s, first in placed]
        assert all(a_end < b_start for (_, a_end), (b_start, _) in pairwise(ends))


# --- Statement-only spend (S-29.1) ---------------------------------------------------------------


def test_statement_only_spend_joins_a_trip(client: TestClient, asha: User) -> None:
    from tests.test_spend_ledger import Books

    ids = mumbai(asha.id)
    books = Books(asha.id)
    card = books.account("credit_card")
    taxi = books.row(
        card,
        "25.50",
        merchant="Meru Cabs",
        category_name="Fuel and transport",
        day=d("2026-01-15"),
        foreign_amount=Decimal("600.00"),
        foreign_currency="INR",
        merchant_country="IN",
    )
    streaming = books.row(  # a bill paid from anywhere
        card, "56.00", merchant="Netflix", category_name="Subscriptions", day=d("2026-01-15")
    )
    at_home = books.row(
        card, "90.00", merchant="Spinneys", category_name="Groceries", day=d("2026-01-16")
    )
    regroup(asha.id)

    with user_session(asha.id) as db:
        held = {r.txn_id for r in db.scalars(select(TripItem)) if r.txn_id is not None}
    assert held == {taxi}
    assert streaming not in held and at_home not in held

    [body] = listed(client)
    assert body["local"]["aed"] == "95.63"  # 19.13 + 51.00 + 25.50
    assert body["items"] == 5
    detail = client.get(f"/trips/{body['id']}").json()
    [row] = [i for i in detail["items"] if i["invoice_id"] is None]
    assert (row["id"], row["merchant"], row["amount_aed"]["aed"]) == (
        str(taxi),
        "Meru Cabs",
        "25.50",
    )

    # Taken out by its id, it stays out; put back, it counts again.
    assert client.delete(f"/trips/{body['id']}/items/{taxi}").status_code == 204
    regroup(asha.id)
    assert listed(client)[0]["local"]["aed"] == "70.13"
    back = client.post(f"/trips/{body['id']}/items", json={"txn_id": str(taxi)})
    assert back.status_code == 200, back.text
    assert listed(client)[0]["local"]["aed"] == "95.63"
    both = {"invoice_id": str(ids["dinner"]), "txn_id": str(taxi)}
    assert client.post(f"/trips/{body['id']}/items", json=both).status_code == 422

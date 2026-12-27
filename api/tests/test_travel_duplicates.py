"""One row per flight and per traveller, and quick bulk deletes (S-34.28).

The emails are made up. They follow what a year of real ones showed: a flight printed with and
without its number, a whole journey next to its legs, and a revised itinerary.
"""

import datetime as dt
import uuid
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents import service
from app.flights.people import person_key, spellings
from app.flights.service import Filters, travel
from app.flights.sync import Found, Price, Sighting, group_sightings, sync_flights
from app.models import Document, Flight, User
from app.storage import get_storage
from tests.helpers import make_user, signed_in

DAY = dt.date(2026, 12, 12)
NEXT = DAY + dt.timedelta(days=1)
RAVI = "EXAMPLE/RAVIDAS MR"


def sent(day: int) -> dt.datetime:
    return dt.datetime(2026, 12, day, 9, tzinfo=dt.UTC)


def seen(
    number: str | None, origin: str, destination: str, day: dt.date = DAY, **values: Any
) -> Sighting:
    ref = values.pop("ref", "ABC123")
    document_id = values.pop("document", None) or uuid.uuid4()
    refs = frozenset({ref} if ref else ())
    return Sighting(document_id, day, number, origin, destination, refs=refs, **values)


def rows(*sightings: Sighting) -> set[tuple[str | None, str, str]]:
    found = [f.values() for f in group_sightings(sightings)]
    return {(v["flight_number"], v["origin"], v["destination"]) for v in found}


def only(found: list[Found], number: str) -> Found:
    return next(f for f in found if f.sightings[0].flight_number == number)


# --- Travellers ---


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Ravidas Example", "Mr Ravi Das Example"),
        ("EXAMPLE / RAVI DAS", "Ravidas Example"),
        ("Example Ravidas", "Ravi Das Example"),
        ("Ms Namrata Priyadarshini", "PRIYADHARSHINI/NAMRATA MRS"),
        ("Preeti Example", "Priti Example"),
        ("Mohammed Example", "Mohamed Example"),
    ],
)
def test_one_person_however_spelled(one: str, other: str) -> None:
    assert person_key(one) == person_key(other)


@pytest.mark.parametrize(
    ("one", "other"),
    [
        ("Priyanshi Example", "Priyanshu Example"),  # one letter apart, two people
        ("Ravi Example", "Rani Example"),
        ("Ravi Example", "Ravi Das Example"),
        ("Asha Example", "Asha Sample"),
    ],
)
def test_two_people_stay_two(one: str, other: str) -> None:
    assert person_key(one) != person_key(other)


def test_the_most_used_spelling_is_shown() -> None:
    names = ["RAVIDAS EXAMPLE", "Mr Ravi Das Example", "Ravi Das Example"]
    assert set(spellings(names).values()) == {"Ravi Das Example"}


# --- Flights ---


def test_a_flight_without_its_number_joins_the_numbered_one() -> None:
    whole = seen(None, "BBI", "DEL", airline="Air India Express")
    numbered = seen("IX1058", "BBI", "DEL")
    [flight] = group_sightings([whole, numbered])
    assert flight.values()["flight_number"] == "IX1058"
    assert flight.document_ids() == {whole.document_id, numbered.document_id}


def test_two_groups_on_one_flight_stay_two() -> None:
    ours = seen("IX247", "IDR", "AUH", ref="OURS11", passengers=[RAVI])
    theirs = seen(None, "IDR", "AUH", ref="THEIRS", passengers=["Someone Else"])
    assert rows(ours, theirs) == {("IX247", "IDR", "AUH"), (None, "IDR", "AUH")}


def test_a_whole_journey_goes_when_its_legs_are_known() -> None:
    price = Price(Decimal("900.00"), "AED", None, Decimal("900.00"), uuid.uuid4())
    journey = seen(None, "BBI", "AUH", price=price)
    legs = [seen("IX1243", "BBI", "BOM"), seen("IX261", "BOM", "AUH", NEXT)]
    found = group_sightings([journey, *legs])
    assert len(found) == 2
    first = only(found, "IX1243")
    assert first.values()["amount"] == Decimal("900.00")
    assert journey.document_id in first.document_ids()


def test_a_whole_journey_stays_when_a_leg_is_missing() -> None:
    assert len(rows(seen(None, "IXC", "AUH"), seen("IX2026", "IXC", "BLR"))) == 2


def test_a_revised_booking_keeps_the_latest_flights_and_the_price() -> None:
    price = Price(Decimal("500.00"), "INR", None, Decimal("22.00"), uuid.uuid4())
    revised, ticket = uuid.uuid4(), uuid.uuid4()
    old = [
        seen("6E872", "BBI", "HYD", sent_at=sent(1), document=ticket, price=price),
        seen("6E1448", "HYD", "AUH", NEXT, sent_at=sent(1), document=ticket, passengers=[RAVI]),
    ]
    new = [
        seen("6E5374", "BBI", "AMD", sent_at=sent(11), document=revised),
        seen("6E6238", "BBI", "AMD", sent_at=sent(11), document=revised, departure_time="20:05"),
        seen("6E1431", "AMD", "AUH", NEXT, sent_at=sent(11), document=revised),
    ]
    found = group_sightings([*old, *new])
    assert {f.sightings[0].flight_number for f in found} == {"6E6238", "6E1431"}
    first, last = only(found, "6E6238"), only(found, "6E1431")
    assert first.values()["amount"] == Decimal("500.00")
    assert first.document_ids() == {ticket, revised}
    assert last.values()["passengers"] == [RAVI]


@pytest.mark.parametrize(
    "change",
    [
        {"ref": "OTHER1"},  # another booking
        {"passengers": ["Someone Else"]},  # the family flies apart
        {"sent_at": None},  # an upload: nothing says which is newer
    ],
)
def test_other_flights_that_day_are_no_revision(change: dict[str, Any]) -> None:
    first = seen("EY1", "AUH", "DXB", sent_at=sent(1), passengers=[RAVI])
    other = seen("EY2", "AUH", "DOH", **{"sent_at": sent(5), "passengers": [RAVI], **change})
    assert len(rows(first, other)) == 2


def test_two_flights_one_email_lists_are_both_kept() -> None:
    ticket = uuid.uuid4()
    legs = [
        seen("EY1", "AUH", "BAH", sent_at=sent(1), document=ticket),
        seen("EY2", "BAH", "AUH", sent_at=sent(1), document=ticket),
        seen("EY3", "AUH", "DOH", sent_at=sent(1), document=ticket),
        seen("EY3", "AUH", "DOH", sent_at=sent(9)),  # its boarding pass, later
    ]
    assert len(rows(*legs)) == 3


# --- From documents to the Travel page ---


def record(
    db: Session, user_id: uuid.UUID, day: int, names: list[str], *legs: tuple[str | None, str, str]
) -> None:
    segments = [
        {"flight_number": n, "origin": o, "destination": d, "departure_date": DAY.isoformat()}
        for n, o, d in legs
    ]
    data = {"booking_reference": "ABC123", "passengers": names, "segments": segments}
    db.add(document(user_id, extraction={"data": data}, doc_kind="travel_record", day=day))


def document(user_id: uuid.UUID, *, day: int = 1, **values: Any) -> Document:
    return Document(
        user_id=user_id,
        source_channel="gmail",
        original_filename="mail.html",
        mime="text/html",
        size_bytes=1,
        sha256=uuid.uuid4().hex * 2,
        status="processed",
        source_email={"sent_at": sent(day).isoformat()},
        **values,
    )


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db, email="asha@example.com", name="Asha")


def test_existing_flights_follow_the_rules_and_a_second_sync_changes_nothing(asha: User) -> None:
    with user_session(asha.id) as db:
        db.add(  # as an earlier sync left it
            Flight(
                user_id=asha.id,
                flight_date=DAY,
                origin="BBI",
                destination="HYD",
                flight_number="6E872",
                match_key=f"{DAY}|6E872",
                passengers=[],
            )
        )
        record(db, asha.id, 1, ["Mr Ravi Das Example"], ("6E872", "BBI", "HYD"))
        record(db, asha.id, 5, [RAVI], ("6E6238", "BBI", "AMD"))
        record(db, asha.id, 6, ["Ravi Das Example"], ("6E6238", "BBI", "AMD"))
        db.commit()
        sync_flights(db, asha.id)
        db.commit()
        [flight] = db.scalars(select(Flight)).all()
        assert (flight.flight_number, len(flight.passengers)) == ("6E6238", 1)
        again = sync_flights(db, asha.id)
        assert (again.created, again.deleted, again.flights) == (0, 0, 1)
        shown = travel(db, asha.id, Filters(person="Ravidas Example"))
        assert len(shown.flights) == 1
        assert len(shown.options_people) == 1


# --- Bulk delete ---


def counted(calls: list[str], name: str, real: Callable[..., Any]) -> Callable[..., Any]:
    def call(*args: Any) -> Any:
        calls.append(name)
        return real(*args)

    return call


def test_a_bulk_delete_works_things_out_once(asha: User, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    for name in ("refresh_accounts", "group_trips", "sync_flights"):
        monkeypatch.setattr(service, name, counted(calls, name, getattr(service, name)))
    with user_session(asha.id) as db:
        documents = [document(asha.id) for _ in range(50)]
        db.add_all(documents)
        db.commit()
        ids = [str(d.id) for d in documents]
    with signed_in(asha.email) as client:
        response = client.post("/documents/delete", json={"ids": ids})
    assert response.json() == {"deleted": 50, "missing": 0}
    assert sorted(calls) == ["group_trips", "refresh_accounts", "sync_flights"]
    with user_session(asha.id) as db:
        assert db.scalar(select(func.count()).select_from(Document)) == 0


def test_a_part_deleted_before_its_whole(asha: User) -> None:
    with user_session(asha.id) as db:
        whole = document(asha.id)
        db.add(whole)
        db.flush()
        part = document(asha.id, split_from=whole.id, split_first_page=1, split_last_page=1)
        db.add(part)
        db.commit()
        assert service.delete_documents(db, get_storage(), [part, whole]) == 2
        assert db.scalar(select(func.count()).select_from(Document)) == 0

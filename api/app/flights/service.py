"""The Travel page's reads and the user's own edits (S-34.20, architecture §11).

**Reads.** `travel` lists the user's flights (not the ones they removed), newest first, each with
its cities, countries and distance (`app.trips.airports`), its travellers and the documents it was
read from. Filters (year, person, airline, country) narrow the list and its totals: flights,
countries (every country a flight leaves or lands in), airlines and kilometres flown; the counts
by year leave the year filter out, so the timeline keeps every year. The filter options come from
every flight.

**People.** Names are printed many ways (`SHARMA/ASHA MS`, `Asha Sharma`): `person` reads a name
as "First Last", without titles, so one traveller is one person in the filter.

**Edits.** A flight added by hand is `source = user`. Changing a flight marks it `user_edited`, so
sync never changes it again. Removing a flight deletes one added by hand and hides one read from
documents (`excluded`), so sync never brings it back.
"""

import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.documents.screenshots import user_lock
from app.flights.sync import airline_of, match_key, merge_names
from app.fx.convert import to_aed
from app.models import Document, Flight, FlightDocument, FlightSource, Invoice
from app.trips.airports import Airport, airport, distance_km

_TITLES = frozenset({"MR", "MRS", "MS", "MISS", "MSTR", "MASTER", "DR", "PROF", "CHD", "INF"})


def person(name: str) -> str:
    """A passenger name as "First Last": `SHARMA/ASHA MS` → `Asha Sharma`."""
    text = " ".join(name.replace(".", " ").split())
    if "/" in text:
        last, _, first = text.partition("/")
        text = f"{first} {last}"
    words = [w for w in text.split() if w.upper() not in _TITLES]
    joined = " ".join(words) or text
    return joined.title() if joined.isupper() or joined.islower() else joined


def _person_key(name: str) -> str:
    return person(name).casefold()


@dataclass
class Place:
    code: str | None  # the IATA code, when known
    label: str | None  # the city, else as printed
    country: str | None


def place_of(value: str | None) -> tuple[Place, Airport | None]:
    found = airport(value)
    if found is not None:
        return Place(found.code, found.city, found.country), found
    return Place(None, value, None), None


@dataclass
class LinkedDocument:
    id: uuid.UUID
    filename: str | None
    doc_kind: str | None
    invoice_id: uuid.UUID | None


@dataclass
class FlightView:
    flight: Flight
    origin: Place
    destination: Place
    distance_km: int | None
    people: list[str]
    documents: list[LinkedDocument] = field(default_factory=list)

    @property
    def countries(self) -> set[str]:
        return {c for c in (self.origin.country, self.destination.country) if c}


@dataclass
class Filters:
    year: int | None = None
    person: str | None = None
    airline: str | None = None
    country: str | None = None


@dataclass
class Totals:
    flights: int = 0
    countries: int = 0
    airlines: int = 0
    distance_km: int = 0


@dataclass
class Travel:
    flights: list[FlightView]
    totals: Totals
    years: list[tuple[int, int]]  # (year, flights), newest first
    options_years: list[int]
    options_people: list[str]
    options_airlines: list[str]
    options_countries: list[str]


def view_of(flight: Flight, documents: Sequence[LinkedDocument] = ()) -> FlightView:
    origin, from_airport = place_of(flight.origin)
    destination, to_airport = place_of(flight.destination)
    distance = round(distance_km(from_airport, to_airport)) if from_airport and to_airport else None
    people = list(dict.fromkeys(person(p) for p in flight.passengers or []))
    return FlightView(flight, origin, destination, distance, people, list(documents))


def _documents(db: Session, user_id: uuid.UUID) -> dict[uuid.UUID, list[LinkedDocument]]:
    rows = db.execute(
        select(FlightDocument.flight_id, Document.id, Document.original_filename, Document.doc_kind)
        .join(Document, Document.id == FlightDocument.document_id)
        .where(FlightDocument.user_id == user_id)
        .order_by(Document.created_at, Document.id)
    ).all()
    document_ids = list({row[1] for row in rows})
    invoices: dict[uuid.UUID, uuid.UUID] = {}
    if document_ids:
        for invoice_id, document_id in db.execute(
            select(Invoice.id, Invoice.document_id).where(
                Invoice.user_id == user_id, Invoice.document_id.in_(document_ids)
            )
        ):
            invoices.setdefault(document_id, invoice_id)
    found: dict[uuid.UUID, list[LinkedDocument]] = {}
    for flight_id, document_id, filename, doc_kind in rows:
        found.setdefault(flight_id, []).append(
            LinkedDocument(document_id, filename, doc_kind, invoices.get(document_id))
        )
    return found


def views(db: Session, user_id: uuid.UUID) -> list[FlightView]:
    """Every flight the user hasn't removed, newest first."""
    flights = db.scalars(
        select(Flight)
        .where(Flight.user_id == user_id, Flight.excluded.is_(False))
        .order_by(Flight.flight_date.desc(), Flight.departure_time.desc().nulls_last(), Flight.id)
    ).all()
    documents = _documents(db, user_id)
    return [view_of(f, documents.get(f.id, ())) for f in flights]


def _matches(view: FlightView, filters: Filters, *, year: bool = True) -> bool:
    flight = view.flight
    if year and filters.year is not None and flight.flight_date.year != filters.year:
        return False
    if filters.person and filters.person.casefold() not in {p.casefold() for p in view.people}:
        return False
    if filters.airline and (flight.airline or "").casefold() != filters.airline.casefold():
        return False
    return not (filters.country and filters.country.upper() not in view.countries)


def totals_of(flights: Sequence[FlightView]) -> Totals:
    return Totals(
        flights=len(flights),
        countries=len({c for v in flights for c in v.countries}),
        airlines=len({v.flight.airline.casefold() for v in flights if v.flight.airline}),
        distance_km=sum(v.distance_km or 0 for v in flights),
    )


def travel(db: Session, user_id: uuid.UUID, filters: Filters) -> Travel:
    every = views(db, user_id)
    shown = [v for v in every if _matches(v, filters)]
    by_year = Counter(v.flight.flight_date.year for v in every if _matches(v, filters, year=False))
    people: dict[str, str] = {}
    for view in every:
        for name in view.people:
            people.setdefault(name.casefold(), name)
    airlines: dict[str, str] = {}
    for view in every:
        if view.flight.airline:
            airlines.setdefault(view.flight.airline.casefold(), view.flight.airline)
    return Travel(
        flights=shown,
        totals=totals_of(shown),
        years=sorted(by_year.items(), reverse=True),
        options_years=sorted({v.flight.flight_date.year for v in every}, reverse=True),
        options_people=sorted(people.values(), key=str.casefold),
        options_airlines=sorted(airlines.values(), key=str.casefold),
        options_countries=sorted({c for v in every for c in v.countries}),
    )


def get_flight(db: Session, user_id: uuid.UUID, flight_id: uuid.UUID) -> Flight | None:
    """The flight, locked against a sync running at the same time (`user_lock`)."""
    user_lock(db, user_id)
    return db.scalar(
        select(Flight).where(
            Flight.user_id == user_id, Flight.id == flight_id, Flight.excluded.is_(False)
        )
    )


def one_view(db: Session, user_id: uuid.UUID, flight: Flight) -> FlightView:
    return view_of(flight, _documents(db, user_id).get(flight.id, ()))


def _priced(db: Session, values: dict[str, Any]) -> dict[str, Any]:
    """The AED amount and rate for a price the user typed, on the flight's day."""
    amount: Decimal | None = values.get("amount")
    currency: str | None = values.get("currency")
    if amount is None or currency is None:
        return {**values, "amount": None, "currency": None, "fx_rate": None, "amount_aed": None}
    aed = to_aed(db, amount, currency, values["flight_date"])
    return {**values, "fx_rate": aed.fx_rate, "amount_aed": aed.grand_total_aed}


def _filled(values: dict[str, Any]) -> dict[str, Any]:
    if not values.get("airline"):
        values["airline"] = airline_of(values.get("flight_number"))
    values["passengers"] = merge_names(values.get("passengers") or [])
    return values


def create(db: Session, user_id: uuid.UUID, values: dict[str, Any]) -> Flight:
    user_lock(db, user_id)
    values = _filled(_priced(db, values))
    flight = Flight(
        user_id=user_id,
        source=FlightSource.USER.value,
        match_key=match_key(
            values["flight_date"],
            values.get("flight_number"),
            values.get("origin"),
            values.get("destination"),
        ),
        **values,
    )
    db.add(flight)
    db.commit()
    return flight


PRICE_FIELDS = frozenset({"amount", "currency", "flight_date"})


def update(db: Session, flight: Flight, changes: dict[str, Any]) -> Flight:
    """Apply the user's changes; sync keeps them from now on."""
    current = {
        name: getattr(flight, name)
        for name in (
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
    values = {**current, **changes}
    if PRICE_FIELDS & changes.keys():
        values = _priced(db, values)
        if "amount" in changes or "currency" in changes:
            flight.invoice_id = None  # the user's own price now
    values = _filled(values)
    for name, value in values.items():
        setattr(flight, name, value)
    flight.user_edited = True
    if flight.source == FlightSource.USER.value:
        flight.match_key = match_key(
            flight.flight_date, flight.flight_number, flight.origin, flight.destination
        )
    db.commit()
    return flight


def remove(db: Session, flight: Flight) -> None:
    if flight.source == FlightSource.USER.value:
        db.delete(flight)
    else:
        flight.excluded = True
    db.commit()

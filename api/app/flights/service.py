"""The Travel page's reads and the user's own edits (S-34.20, S-34.35, architecture §11).

**Reads.** `travel` lists the user's flights (not the ones they removed), newest first, each with
its cities, countries and distance (`app.trips.airports`), its travellers and the documents it was
read from. Filters (year, person, airline, country) narrow the list and its totals: flights,
countries (every country a flight leaves or lands in), airlines and kilometres flown; the counts
by year leave the year filter out, so the timeline keeps every year. The filter options come from
every flight.

**Modes (S-34.35).** A journey is a flight, or a train, bus or cab journey (`mode`); the `mode`
filter keeps one of them and the totals count each. A flight's places are airports; a train's or
bus's are read from the station code or place printed (`app.trips.places`, with the country of its
invoice to choose between cities of one name), and its distance is the straight line between the
two cities. A cab ride is placed in its `city`, and where none was read in the country of its
receipt; it adds no distance. Airlines are counted over flights only.

**Coordinates (S-34.37).** Each place the app knows carries its latitude and longitude, for the
Travel map: an airport's, a city's (a station's city), a cab ride's city. A cab's pickup and
drop-off are addresses and never have any.

**People.** Names are printed many ways (`SHARMA/ASHA MS`, `Asha Sharma`): `person` reads a name
as "First Last", without titles, so one traveller is one person in the filter.

**Spend (S-34.36).** A journey's price is split evenly between its travellers, the last one taking
the rounding cent (`split`), so the shares always add up to the price. The totals give the spend
in AED over the filtered list, how many of its journeys have a price, and each traveller's
journeys and share (`by_person`; a journey with nobody named counts under no name, shown as "Not
known"). With the person filter on, each journey carries that person's share and the spend is the
sum of their shares.

**Edits.** A flight added by hand is `source = user`. Changing a flight marks it `user_edited`, so
sync never changes it again. Removing a flight deletes one added by hand and hides one read from
documents (`excluded`), so sync never brings it back.
"""

import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.documents.screenshots import user_lock
from app.flights.people import person_key, spellings
from app.flights.sync import airline_of, match_key, merge_names, share
from app.fx.convert import to_aed
from app.models import Document, Flight, FlightDocument, FlightSource, Invoice, Mode
from app.trips.airports import Airport, airport, distance_km
from app.trips.places import Spot, place


@dataclass
class Place:
    code: str | None  # the IATA code, when known
    label: str | None  # the city, else as printed
    country: str | None
    # Where it is, for the map (S-34.37); None when the place isn't known.
    lat: float | None = None
    lon: float | None = None

    @classmethod
    def at(cls, code: str | None, where: Airport | Spot) -> "Place":
        return cls(code, where.city, where.country, round(where.lat, 4), round(where.lon, 4))


def place_of(
    value: str | None, mode: str = Mode.FLIGHT.value, country: str | None = None
) -> tuple[Place, Airport | Spot | None]:
    """Where a printed origin or destination is. A flight's is its airport; a train's, bus's or
    cab's the city it names (`country`: its document's), else the airport of a printed code."""
    found = airport(value)
    if mode == Mode.FLIGHT.value:
        if found is not None:
            return Place.at(found.code, found), found
        return Place(None, value, None), None
    spot = place(value, country)
    if spot is not None:
        code = value.strip().upper() if value and value.strip().isupper() else None
        return Place.at(code if code and len(code) <= 5 else None, spot), spot
    if found is not None:
        return Place.at(found.code, found), found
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
    city: Place | None = None  # a cab ride's
    # The filtered traveller's share of the price (S-34.36); None with no person filter.
    share_amount: Decimal | None = None
    share_aed: Decimal | None = None

    @property
    def countries(self) -> set[str]:
        places = (self.origin, self.destination, self.city)
        return {p.country for p in places if p is not None and p.country}


@dataclass
class Filters:
    year: int | None = None
    person: str | None = None
    airline: str | None = None
    country: str | None = None
    mode: str | None = None


@dataclass
class PersonSpend:
    name: str | None  # None: journeys with no traveller named
    journeys: int = 0
    spend_aed: Decimal = Decimal("0.00")


@dataclass
class Totals:
    flights: int = 0  # journeys of every mode
    countries: int = 0
    airlines: int = 0
    distance_km: int = 0
    by_mode: dict[str, int] = field(default_factory=dict)
    spend_aed: Decimal = Decimal("0.00")  # the filtered traveller's share, with a person filter
    priced: int = 0  # journeys with a price in AED
    by_person: list[PersonSpend] = field(default_factory=list)  # most spend first


@dataclass
class Travel:
    flights: list[FlightView]
    totals: Totals
    years: list[tuple[int, int]]  # (year, flights), newest first
    options_years: list[int]
    options_people: list[str]
    options_airlines: list[str]
    options_countries: list[str]
    options_modes: list[str] = field(default_factory=list)


def _cab_place(flight: Flight, country: str | None) -> Place:
    """Where a cab ride was: its city, else only the country of its receipt."""
    spot = place(flight.city, country)
    if spot is not None:
        return Place.at(None, spot)
    return Place(None, flight.city, country)


def view_of(
    flight: Flight,
    shown: dict[str, str],
    documents: Sequence[LinkedDocument] = (),
    country: str | None = None,
) -> FlightView:
    """`shown`: how each traveller's name is spelled (`_spellings`). `country`: its invoice's,
    for a train, bus or cab."""
    people = list(dict.fromkeys(shown[person_key(p)] for p in flight.passengers or []))
    if flight.mode == Mode.CAB.value:
        # Pickup and drop-off are addresses: shown as printed, never looked up.
        return FlightView(
            flight,
            Place(None, flight.origin, None),
            Place(None, flight.destination, None),
            None,
            people,
            list(documents),
            _cab_place(flight, country),
        )
    origin, start = place_of(flight.origin, flight.mode, country)
    destination, end = place_of(flight.destination, flight.mode, country)
    distance = round(distance_km(start, end)) if start and end else None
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


def _countries(db: Session, user_id: uuid.UUID) -> dict[uuid.UUID, str]:
    """The country of the invoice each journey's price came from."""
    rows = db.execute(
        select(Flight.id, Invoice.country)
        .join(Invoice, Invoice.id == Flight.invoice_id)
        .where(Flight.user_id == user_id, Invoice.country.is_not(None))
    ).all()
    return {flight_id: country for flight_id, country in rows if country}


def _spellings(flights: Iterable[Flight]) -> dict[str, str]:
    """One spelling for each traveller over all of the user's flights."""
    return spellings(name for flight in flights for name in flight.passengers or [])


def views(db: Session, user_id: uuid.UUID) -> list[FlightView]:
    """Every flight the user hasn't removed, newest first."""
    flights = db.scalars(
        select(Flight)
        .where(Flight.user_id == user_id, Flight.excluded.is_(False))
        .order_by(Flight.flight_date.desc(), Flight.departure_time.desc().nulls_last(), Flight.id)
    ).all()
    documents = _documents(db, user_id)
    shown = _spellings(flights)
    countries = _countries(db, user_id)
    return [view_of(f, shown, documents.get(f.id, ()), countries.get(f.id)) for f in flights]


def _matches(view: FlightView, filters: Filters, *, year: bool = True) -> bool:
    flight = view.flight
    if year and filters.year is not None and flight.flight_date.year != filters.year:
        return False
    if filters.person and person_key(filters.person) not in map(person_key, view.people):
        return False
    if filters.mode and flight.mode != filters.mode:
        return False
    if filters.airline and (flight.airline or "").casefold() != filters.airline.casefold():
        return False
    return not (filters.country and filters.country.upper() not in view.countries)


def split(total: Decimal | None, people: Sequence[str]) -> dict[str | None, Decimal]:
    """A price split evenly between a journey's travellers, the last one taking the rounding
    cent; all of it under no name when nobody is named. Empty with no price."""
    if total is None:
        return {}
    if not people:
        return {None: total}
    return dict(zip(people, share(total, len(people)), strict=True))


def _share_of(total: Decimal | None, people: Sequence[str], person: str) -> Decimal | None:
    key = person_key(person)
    return next(
        (part for name, part in split(total, people).items() if name and person_key(name) == key),
        None,
    )


def with_shares(view: FlightView, person: str) -> FlightView:
    """The journey with `person`'s share of its price, in its currency and in AED."""
    view.share_amount = _share_of(view.flight.amount, view.people, person)
    view.share_aed = _share_of(view.flight.amount_aed, view.people, person)
    return view


def by_person_of(flights: Sequence[FlightView]) -> list[PersonSpend]:
    """Each traveller's journeys and share of their prices: most spend first, then by name, and
    the journeys with nobody named last."""
    found: dict[str | None, PersonSpend] = {}
    for view in flights:
        shares = split(view.flight.amount_aed, view.people)
        names: Sequence[str | None] = view.people or [None]
        for name in names:
            row = found.setdefault(name, PersonSpend(name))
            row.journeys += 1
            row.spend_aed += shares.get(name, Decimal("0.00"))
    return sorted(
        found.values(),
        key=lambda row: (row.name is None, -row.spend_aed, (row.name or "").casefold()),
    )


def totals_of(flights: Sequence[FlightView], person: str | None = None) -> Totals:
    """`person`: the traveller filtered by, whose shares the spend then is."""
    prices = [v.share_aed if person else v.flight.amount_aed for v in flights]
    return Totals(
        spend_aed=sum((p for p in prices if p is not None), Decimal("0.00")),
        priced=sum(p is not None for p in prices),
        by_person=by_person_of(flights),
        flights=len(flights),
        countries=len({c for v in flights for c in v.countries}),
        airlines=len(
            {
                v.flight.airline.casefold()
                for v in flights
                if v.flight.airline and v.flight.mode == Mode.FLIGHT.value
            }
        ),
        distance_km=sum(v.distance_km or 0 for v in flights),
        by_mode=dict(Counter(v.flight.mode for v in flights)),
    )


def travel(db: Session, user_id: uuid.UUID, filters: Filters) -> Travel:
    every = views(db, user_id)
    shown = [v for v in every if _matches(v, filters)]
    if filters.person:
        shown = [with_shares(v, filters.person) for v in shown]
    by_year = Counter(v.flight.flight_date.year for v in every if _matches(v, filters, year=False))
    people = {name for view in every for name in view.people}
    airlines: dict[str, str] = {}
    for view in every:
        if view.flight.airline and view.flight.mode == Mode.FLIGHT.value:
            airlines.setdefault(view.flight.airline.casefold(), view.flight.airline)
    return Travel(
        flights=shown,
        totals=totals_of(shown, filters.person),
        years=sorted(by_year.items(), reverse=True),
        options_years=sorted({v.flight.flight_date.year for v in every}, reverse=True),
        options_people=sorted(people, key=str.casefold),
        options_airlines=sorted(airlines.values(), key=str.casefold),
        options_countries=sorted({c for v in every for c in v.countries}),
        options_modes=[m.value for m in Mode if any(v.flight.mode == m.value for v in every)],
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
    flights = db.scalars(select(Flight).where(Flight.user_id == user_id)).all()
    return view_of(
        flight,
        _spellings(flights),
        _documents(db, user_id).get(flight.id, ()),
        _countries(db, user_id).get(flight.id),
    )


def _priced(db: Session, values: dict[str, Any]) -> dict[str, Any]:
    """The AED amount and rate for a price the user typed, on the flight's day."""
    amount: Decimal | None = values.get("amount")
    currency: str | None = values.get("currency")
    if amount is None or currency is None:
        return {**values, "amount": None, "currency": None, "fx_rate": None, "amount_aed": None}
    aed = to_aed(db, amount, currency, values["flight_date"])
    return {**values, "fx_rate": aed.fx_rate, "amount_aed": aed.grand_total_aed}


def _filled(values: dict[str, Any]) -> dict[str, Any]:
    is_flight = values.get("mode", Mode.FLIGHT.value) == Mode.FLIGHT.value
    if not values.get("airline") and is_flight:
        values["airline"] = airline_of(values.get("flight_number"))
    if values.get("mode", Mode.FLIGHT.value) != Mode.CAB.value:
        values["city"] = None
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
            values.get("mode", Mode.FLIGHT.value),
        ),
        **values,
    )
    db.add(flight)
    db.commit()
    return flight


def _price_changed(flight: Flight, changes: dict[str, Any]) -> bool:
    """The user typed another price or currency. The edit form sends every field, so a field
    being sent says nothing: only a different value does (S-36.6)."""
    amount = changes.get("amount", flight.amount)
    typed = (None if amount is None else Decimal(amount), changes.get("currency", flight.currency))
    return typed != (flight.amount, flight.currency)


def update(db: Session, flight: Flight, changes: dict[str, Any]) -> Flight:
    """Apply the user's changes; sync keeps them from now on. A new price or currency is
    converted to AED on the flight's day and becomes the user's own, unlinked from its invoice;
    any other edit (the seat, the date) keeps the AED amount and the invoice link."""
    current = {
        name: getattr(flight, name)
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
    values = {**current, **changes}
    if _price_changed(flight, changes):
        values = _priced(db, values)
        flight.invoice_id = None  # the user's own price now
    values = _filled(values)
    for name, value in values.items():
        setattr(flight, name, value)
    flight.user_edited = True
    if flight.source == FlightSource.USER.value:
        flight.match_key = match_key(
            flight.flight_date,
            flight.flight_number,
            flight.origin,
            flight.destination,
            flight.mode,
        )
    db.commit()
    return flight


def remove(db: Session, flight: Flight) -> None:
    if flight.source == FlightSource.USER.value:
        db.delete(flight)
    else:
        flight.excluded = True
    db.commit()

"""Flights, and train, bus and cab journeys, read from the user's documents (S-34.20, S-34.35,
architecture §11).

**Sightings.** Every flight segment a finished document names is a sighting:

- a travel booking invoice (`is_travel_booking`, not a refund) whose document is processed or needs
  review: each segment of its travel category fields that is a flight (it has a flight number, or
  the booking is a flight). Its passengers are the booking's. The price is the booking's total
  shared evenly over its flights (the last flight takes the rounding cents), and only from the
  invoice that counts in totals (of a booking's documents, the one that counts, S-22.2);
- a `travel_record` document (a boarding pass, itinerary, booking confirmation with no price,
  airline email, triage v6) that is processed: each segment its extraction read. No price.

**One flight, one row.** Sightings of the same flight number on the same day (or, without a flight
number, the same route on the same day) are one flight when their booking references meet, or
when one of them has none: an e-ticket and its boarding pass are one row, two families on the same
flight with different PNRs are two. Then, inside one booking (S-34.28, `settle_bookings`):

- a flight printed without its number joins the numbered one on the same day and route;
- a revised booking: of two flights from the same airport, or into the same one, on the same day
  for the same travellers, the one in the latest email stays;
- a whole journey printed without a number goes when the booking's legs cover it.

What goes leaves its documents, travellers and price to the flight that stays. A row takes the first
value each sighting gives, the airline from the flight number's code when no name is printed
(`airlines.json`), and every passenger.

**Trains, buses and cabs (S-34.35).** The same rows, with another `mode`:

- every leg of a travel booking whose `booking_type` is `train` or `bus`, and of a travel record
  (v2) leg marked so, is a journey of that mode: the station code or place as printed, the train
  number as printed, the operator printed for the leg, else the merchant. Legs of the same mode,
  day and route are one journey when their references meet or one side has none. The rules inside
  one booking above are for flights only;
- a cab ride is one journey for each receipt (each ride, when one receipt lists several): a travel
  booking whose `booking_type` is `cab` (travel layer v4: the ride is its one segment, pickup to
  drop-off, and `city`), or any invoice of a ride app (`ride_apps.json`: Uber, Careem, Ola and the
  like, by the merchant's name; not their food or delivery arms, nor an invoice read as a
  restaurant's or grocer's), so rides read before this story are journeys too, with no place
  until read again. Its price is the receipt's. Two receipts are never one ride.

**Keeping the user's edits.** `sync_flights` works out the whole list again (after every document
finishes or is deleted, and by `make sync-flights`). A flight keeps the row already linked to one
of its documents, else a row with the same flight on the same day (one the user added). Rows the
user added (`source = user`) or changed (`user_edited`) keep their details and only gain or lose
document links; rows they removed (`excluded`) stay hidden. Other rows follow the documents: made,
changed, or deleted when no document names them any more. Running it twice changes nothing.

Values are document content: never log them.
"""

import datetime as dt
import json
import logging
import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from decimal import ROUND_DOWN, Decimal
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.categorise.nature import is_travel_booking
from app.db import get_sessionmaker, user_session
from app.documents.refs import normalise_ref
from app.documents.screenshots import FINISHED, user_lock
from app.flights.people import person_key
from app.models import (
    Document,
    DocumentStatus,
    Flight,
    FlightDocument,
    FlightSource,
    Invoice,
    Merchant,
    Mode,
    User,
)
from app.models.invoice import REFUND
from app.pipeline.save import normalise_merchant_name

log = logging.getLogger(__name__)

TRAVEL_RECORD = "travel_record"
AIRLINES_FILE = Path(__file__).with_name("airlines.json")
RIDE_APPS_FILE = Path(__file__).with_name("ride_apps.json")
FLIGHT_BOOKINGS = frozenset({"flight", "package"})
NOT_FLIGHTS = frozenset({"hotel", "train", "bus", "car_rental", "cab"})
GROUND_BOOKINGS = {"train": Mode.TRAIN.value, "bus": Mode.BUS.value}
CAB_BOOKING = "cab"
NOT_RIDES = frozenset({"restaurant", "grocery"})  # an invoice's category: a ride app's food arm
CENT = Decimal("0.01")
_FLIGHT_NUMBER = re.compile(r"^([0-9A-Z]{2})\s?0*([0-9]{1,4}[A-Z]?)$")
_TIME = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
_CODE = re.compile(r"^[A-Z]{3}$")

# Column sizes in `flights`.
PLACE_MAX = 60
AIRLINE_MAX = 100
REFERENCE_MAX = 20
NUMBER_MAX = 10
CABIN_MAX = 40
NAME_MAX = 100


@cache
def airlines() -> dict[str, str]:
    """IATA airline code → name."""
    data: dict[str, str] = json.loads(AIRLINES_FILE.read_text(encoding="utf-8"))
    return data


@cache
def _ride_apps() -> tuple[frozenset[str], tuple[str, ...], frozenset[str]]:
    data: dict[str, list[str]] = json.loads(RIDE_APPS_FILE.read_text(encoding="utf-8"))
    return frozenset(data["names"]), tuple(data["prefixes"]), frozenset(data["not"])


def is_ride_app(merchant: str | None) -> bool:
    """Whether a merchant's name is a cab or ride app's (`ride_apps.json`): one of its names, or
    one of its first words (`Uber India Systems`) without a word of another business (`Uber
    Eats`)."""
    name = normalise_merchant_name(merchant) if merchant else ""
    if not name:
        return False
    names, prefixes, others = _ride_apps()
    if name in names:
        return True
    words = name.split()
    return words[0] in prefixes and not others.intersection(words)


def normalise_flight_number(value: Any) -> str | None:
    """`EK 001` → `EK1`, `6e2134` → `6E2134`; None when it isn't a flight number."""
    if not isinstance(value, str):
        return None
    match = _FLIGHT_NUMBER.match(value.strip().upper())
    if match is None or match.group(2).strip("0") == "":  # IX0: no number was printed
        return None
    return f"{match.group(1)}{match.group(2)}"


def airline_of(flight_number: str | None) -> str | None:
    """The airline's name from a normalised flight number's code."""
    return airlines().get(flight_number[:2]) if flight_number else None


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned[:limit] or None


def _place(value: Any) -> str | None:
    text = _text(value, PLACE_MAX)
    if text is None:
        return None
    return text.upper() if _CODE.match(text.upper()) else text


def _date(value: Any) -> dt.date | None:
    if not isinstance(value, str):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def _names(values: Iterable[Any]) -> list[str]:
    names: dict[str, str] = {}
    for value in values:
        name = _text(value, NAME_MAX)
        if name is not None:
            names.setdefault(person_key(name), name)
    return list(names.values())


def merge_names(*lists: Sequence[str]) -> list[str]:
    """Every name once, in the order first seen (`SHARMA/ASHA` and `Asha Sharma` are one)."""
    return _names(name for names in lists for name in names)


@dataclass(frozen=True)
class Price:
    amount: Decimal
    currency: str
    fx_rate: Decimal | None
    amount_aed: Decimal | None
    invoice_id: uuid.UUID


@dataclass
class Sighting:
    document_id: uuid.UUID
    flight_date: dt.date
    flight_number: str | None
    origin: str | None
    destination: str | None
    departure_time: str | None = None
    airline: str | None = None
    cabin: str | None = None
    reference: str | None = None  # as printed
    refs: frozenset[str] = frozenset()  # normalised, to tell bookings apart
    passengers: list[str] = field(default_factory=list)
    price: Price | None = None
    sent_at: dt.datetime | None = None  # when its email was sent; None for an upload
    mode: str = Mode.FLIGHT.value
    city: str | None = None  # a cab ride's
    ride: int = 0  # a cab ride's place on its receipt

    def key(self) -> str:
        if self.mode == Mode.CAB.value:  # one receipt's ride is never another's
            return f"{self.flight_date.isoformat()}|cab|{self.document_id}#{self.ride}"
        return match_key(
            self.flight_date, self.flight_number, self.origin, self.destination, self.mode
        )


def match_key(
    day: dt.date,
    flight_number: str | None,
    origin: str | None,
    destination: str | None,
    mode: str = Mode.FLIGHT.value,
) -> str:
    """What tells one journey from another: for a flight the day and flight number, else the day
    and route; for a train, bus or cab the day, the mode and the route."""
    if mode != Mode.FLIGHT.value:
        return f"{day.isoformat()}|{mode}|{origin or ''}>{destination or ''}"
    if flight_number:
        return f"{day.isoformat()}|{flight_number}"
    return f"{day.isoformat()}|{origin or ''}>{destination or ''}"


def share(total: Decimal, count: int) -> list[Decimal]:
    """`total` split evenly over `count` parts in cents; the last part takes the remainder."""
    part = (total / count).quantize(CENT, rounding=ROUND_DOWN)
    return [*([part] * (count - 1)), total - part * (count - 1)]


def _is_flight(segment: dict[str, Any], booking_type: Any, doc_kind: str | None) -> bool:
    if normalise_flight_number(segment.get("flight_number")):
        return True
    if booking_type in NOT_FLIGHTS:
        return False
    return booking_type in FLIGHT_BOOKINGS or doc_kind == "flight_ticket"


def _segment_sighting(
    document_id: uuid.UUID,
    segment: dict[str, Any],
    reference: str | None,
    refs: frozenset[str],
    passengers: list[str],
    mode: str = Mode.FLIGHT.value,
) -> Sighting | None:
    day = _date(segment.get("departure_date"))
    if day is None:
        return None
    origin, destination = _place(segment.get("origin")), _place(segment.get("destination"))
    if mode == Mode.FLIGHT.value:
        number = normalise_flight_number(segment.get("flight_number"))
        if number is None and (origin is None or destination is None):
            return None  # nothing to tell this flight by
    else:
        number = _text(segment.get("flight_number"), NUMBER_MAX)  # a train's, as printed
        if origin is None or destination is None:
            return None
    pnr = _text(segment.get("pnr"), REFERENCE_MAX)
    pnr_key = normalise_ref(pnr)
    time = segment.get("departure_time")
    return Sighting(
        document_id=document_id,
        flight_date=day,
        flight_number=number,
        origin=origin,
        destination=destination,
        departure_time=time if isinstance(time, str) and _TIME.match(time) else None,
        airline=_text(segment.get("airline"), AIRLINE_MAX),
        cabin=_text(segment.get("cabin"), CABIN_MAX),
        reference=pnr or reference,
        refs=refs | {pnr_key} if pnr_key else refs,
        passengers=passengers,
        mode=mode,
    )


def _segments(fields: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in fields.get("segments") or [] if isinstance(s, dict)]


def _priced(found: list[Sighting], invoice: Invoice) -> list[Sighting]:
    """`found` with the invoice's total shared evenly over them, when it counts in totals."""
    if found and invoice.counts_in_totals and invoice.grand_total and invoice.currency:
        amounts = share(invoice.grand_total, len(found))
        aed = share(invoice.grand_total_aed, len(found)) if invoice.grand_total_aed else None
        for index, sighting in enumerate(found):
            sighting.price = Price(
                amount=amounts[index],
                currency=invoice.currency,
                fx_rate=invoice.fx_rate,
                amount_aed=aed[index] if aed else None,
                invoice_id=invoice.id,
            )
    return found


def _category_fields(invoice: Invoice) -> dict[str, Any]:
    fields = (invoice.extras or {}).get("category_fields") or {}
    return fields if isinstance(fields, dict) else {}


def is_cab_ride(invoice: Invoice, merchant: str | None) -> bool:
    """A cab receipt: read as one (travel layer v4), or a ride app's invoice that is no other
    kind of booking and not its food arm's."""
    booking_type = _category_fields(invoice).get("booking_type")
    if booking_type == CAB_BOOKING:
        return True
    category = (invoice.extras or {}).get("category")
    return booking_type in (None, "other") and category not in NOT_RIDES and is_ride_app(merchant)


def cab_sightings(invoice: Invoice, merchant: str | None) -> list[Sighting]:
    """The rides on a cab receipt: its segments (pickup to drop-off, travel layer v4), else the
    receipt itself on its own date. Its price is shared over its rides."""
    fields = _category_fields(invoice)
    operator = _text(merchant, AIRLINE_MAX)
    city = _text(fields.get("city"), PLACE_MAX)
    found: list[Sighting] = []
    for segment in _segments(fields):
        day = _date(segment.get("departure_date")) or invoice.date
        if day is None:
            continue
        time = segment.get("departure_time")
        found.append(
            Sighting(
                document_id=invoice.document_id,
                flight_date=day,
                flight_number=None,
                origin=_place(segment.get("origin")),
                destination=_place(segment.get("destination")),
                departure_time=time if isinstance(time, str) and _TIME.match(time) else None,
                airline=_text(segment.get("airline"), AIRLINE_MAX) or operator,
                cabin=_text(segment.get("cabin"), CABIN_MAX),
                mode=Mode.CAB.value,
                city=city,
                ride=len(found),
            )
        )
    if not found and invoice.date is not None:
        found.append(
            Sighting(
                document_id=invoice.document_id,
                flight_date=invoice.date,
                flight_number=None,
                origin=None,
                destination=None,
                airline=operator,
                mode=Mode.CAB.value,
                city=city,
            )
        )
    return _priced(found, invoice)


def invoice_sightings(invoice: Invoice, merchant: str | None = None) -> list[Sighting]:
    """The journeys a travel booking invoice names, with their share of its price: its flights,
    or the legs of a train or bus booking (S-34.35). `merchant`: its name, the operator of a
    train or bus leg that prints none."""
    fields = _category_fields(invoice)
    booking_type = fields.get("booking_type")
    mode = GROUND_BOOKINGS.get(booking_type) if isinstance(booking_type, str) else None
    if mode is None:
        mode = Mode.FLIGHT.value
        segments = [s for s in _segments(fields) if _is_flight(s, booking_type, invoice.doc_kind)]
    else:
        segments = _segments(fields)
    passengers = _names(
        p.get("name") for p in fields.get("passengers") or [] if isinstance(p, dict)
    )
    reference = _text(fields.get("booking_reference"), REFERENCE_MAX)
    refs = frozenset(invoice.booking_refs or ())
    found = [
        s
        for s in (
            _segment_sighting(invoice.document_id, seg, reference, refs, passengers, mode)
            for seg in segments
        )
        if s is not None
    ]
    if mode != Mode.FLIGHT.value:
        operator = _text(merchant, AIRLINE_MAX)
        for sighting in found:
            sighting.airline = sighting.airline or operator
    return _priced(found, invoice)


def record_sightings(document_id: uuid.UUID, data: dict[str, Any]) -> list[Sighting]:
    """The flights a travel record's extraction names, and from v2 its train and bus legs
    (each segment's `mode`). No price."""
    reference = _text(data.get("booking_reference"), REFERENCE_MAX)
    others = [r for r in data.get("supplier_references") or [] if isinstance(r, str)]
    refs = frozenset(k for k in (normalise_ref(r) for r in [reference, *others]) if k)
    passengers = _names(data.get("passengers") or [])
    return [
        s
        for s in (
            _segment_sighting(
                document_id,
                seg,
                reference,
                refs,
                passengers,
                GROUND_BOOKINGS.get(str(seg.get("mode")), Mode.FLIGHT.value),
            )
            for seg in _segments(data)
        )
        if s is not None
    ]


@dataclass
class Found:
    """One flight: its sightings, the first one leading."""

    sightings: list[Sighting]
    # Of a flight this one stands for (a whole journey, or the one before a revision): only their
    # documents, travellers and price count.
    absorbed: list[Sighting] = field(default_factory=list)

    @property
    def refs(self) -> frozenset[str]:
        return frozenset(ref for s in self.sightings for ref in s.refs)

    def joins(self, sighting: Sighting) -> bool:
        mine = self.refs
        return not mine or not sighting.refs or bool(mine & sighting.refs)

    def document_ids(self) -> set[uuid.UUID]:
        return {s.document_id for s in [*self.sightings, *self.absorbed]}

    def people(self) -> set[str]:
        return {person_key(p) for s in self.sightings for p in s.passengers}

    def shares_booking(self, other: "Found") -> bool:
        return bool(self.refs & other.refs)

    def may_share_travellers(self, other: "Found") -> bool:
        mine, theirs = self.people(), other.people()
        return not mine or not theirs or bool(mine & theirs)

    def route(self) -> tuple[Any, Any]:
        return self._first("origin"), self._first("destination")

    def last_sent(self) -> dt.datetime | None:
        return max((s.sent_at for s in self.sightings if s.sent_at), default=None)

    def absorb(self, other: "Found") -> None:
        self.absorbed += [*other.sightings, *other.absorbed]

    def _first(self, name: str) -> Any:
        return next((v for s in self.sightings if (v := getattr(s, name)) is not None), None)

    def values(self) -> dict[str, Any]:
        lead = self.sightings[0]
        price = next((s.price for s in [*self.sightings, *self.absorbed] if s.price), None)
        number = lead.flight_number
        is_flight = lead.mode == Mode.FLIGHT.value
        return {
            "mode": lead.mode,
            "city": self._first("city"),
            "flight_date": lead.flight_date,
            "flight_number": number,
            "departure_time": self._first("departure_time"),
            "origin": self._first("origin"),
            "destination": self._first("destination"),
            "airline": self._first("airline") or (airline_of(number) if is_flight else None),
            "cabin": self._first("cabin"),
            "booking_reference": self._first("reference"),
            "passengers": merge_names(*(s.passengers for s in [*self.sightings, *self.absorbed])),
            "amount": price.amount if price else None,
            "currency": price.currency if price else None,
            "fx_rate": price.fx_rate if price else None,
            "amount_aed": price.amount_aed if price else None,
            "invoice_id": price.invoice_id if price else None,
        }


def _without_number(found: list[Found]) -> list[Found]:
    """Flights printed without a number join the one numbered flight they can only be."""
    numbered = [f for f in found if f.sightings[0].flight_number]
    kept = list(numbered)
    for flight in found:
        lead = flight.sightings[0]
        if lead.flight_number:
            continue
        same = [
            f
            for f in numbered
            if f.sightings[0].flight_date == lead.flight_date
            and f.route() == flight.route()
            and (
                f.shares_booking(flight)
                or (not (f.refs and flight.refs) and f.may_share_travellers(flight))
            )
        ]
        if len(same) == 1:
            number = same[0].sightings[0].flight_number
            same[0].sightings += [replace(s, flight_number=number) for s in flight.sightings]
        else:
            kept.append(flight)
    return kept


def _replaces(new: Found, old: Found) -> bool:
    """Whether `new` is what `old` became when the booking was revised. Nobody leaves one airport,
    or lands at one, twice in a day, unless one document says so (then only the very same route
    twice is a revision: the old flight printed next to the new one)."""
    if not (new.shares_booking(old) and new.may_share_travellers(old)):
        return False
    if new.sightings[0].flight_date != old.sightings[0].flight_date:
        return False
    (origin, destination), (old_origin, old_destination) = new.route(), old.route()
    from_same = origin is not None and origin == old_origin
    to_same = destination is not None and destination == old_destination
    sent, old_sent = new.last_sent(), old.last_sent()
    if sent is None or old_sent is None:
        return False
    if new.document_ids() & old.document_ids():
        timed = [f._first("departure_time") is not None for f in (new, old)]
        return from_same and to_same and (sent > old_sent or timed == [True, False])
    return (from_same or to_same) and sent > old_sent


def _latest_revisions(found: list[Found]) -> list[Found]:
    oldest = dt.datetime.min.replace(tzinfo=dt.UTC)
    newest_first = sorted(
        found,
        key=lambda f: (f.last_sent() or oldest, f._first("departure_time") is not None),
        reverse=True,
    )
    kept: list[Found] = []
    for flight in newest_first:
        numbered = flight.sightings[0].flight_number is not None
        winner = next(
            (f for f in kept if numbered and f.sightings[0].flight_number and _replaces(f, flight)),
            None,
        )
        if winner is None:
            kept.append(flight)
        else:
            winner.absorb(flight)
    return kept


def _first_leg(journey: Found, legs: list[Found]) -> Found | None:
    """The first of two or more `legs` that together make `journey`, each leaving where the one
    before landed, on that day or the next."""
    origin, destination = journey.route()

    def reaches(leg: Found, seen: list[Found]) -> bool:
        if leg.route()[1] == destination:
            return bool(seen)
        day = leg.sightings[0].flight_date
        return any(
            reaches(f, [*seen, leg])
            for f in legs
            if f is not leg
            and f not in seen
            and f.route()[0] == leg.route()[1]
            and 0 <= (f.sightings[0].flight_date - day).days <= 1
        )

    day = journey.sightings[0].flight_date
    starts = [f for f in legs if f.route()[0] == origin and f.sightings[0].flight_date == day]
    return next((f for f in starts if reaches(f, [])), None)


def _without_whole_journeys(found: list[Found]) -> list[Found]:
    kept = [f for f in found if f.sightings[0].flight_number]
    for flight in found:
        if flight.sightings[0].flight_number:
            continue
        legs = [
            f
            for f in found
            if f is not flight and f.shares_booking(flight) and f.may_share_travellers(flight)
        ]
        first = _first_leg(flight, legs)
        if first is None:
            kept.append(flight)
        else:
            first.absorb(flight)
    return kept


def settle_bookings(found: list[Found]) -> list[Found]:
    """One flight for each a booking really has (see the module docstring)."""
    return _without_whole_journeys(_latest_revisions(_without_number(found)))


def _sent_at(source_email: Any) -> dt.datetime | None:
    value = source_email.get("sent_at") if isinstance(source_email, dict) else None
    try:
        sent = dt.datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return sent.replace(tzinfo=dt.UTC) if sent and sent.tzinfo is None else sent


def group_sightings(sightings: Iterable[Sighting]) -> list[Found]:
    """The sightings as flights: same key, and booking references that meet (or are missing).
    Sightings with references are placed first, so one without joins the flight they make."""
    by_key: dict[str, list[Found]] = {}
    ordered = sorted(sightings, key=lambda s: (not s.refs, s.price is None))
    for sighting in ordered:
        flights = by_key.setdefault(sighting.key(), [])
        target = next((f for f in flights if f.joins(sighting)), None)
        if target is None:
            flights.append(Found([sighting]))
        else:
            target.sightings.append(sighting)
    every = [f for group in by_key.values() for f in group]
    by_air = [f for f in every if f.sightings[0].mode == Mode.FLIGHT.value]
    by_ground = [f for f in every if f.sightings[0].mode != Mode.FLIGHT.value]
    found = [*settle_bookings(by_air), *by_ground]
    for flight in found:  # the priced one leads, then the one with the most details
        flight.sightings.sort(key=lambda s: (s.price is None, s.departure_time is None))
    return found


def load_sightings(db: Session, user_id: uuid.UUID) -> list[Sighting]:
    invoices = db.execute(
        select(Invoice, Merchant.name)
        .join(Document, Document.id == Invoice.document_id)
        .outerjoin(Merchant, Merchant.id == Invoice.merchant_id)
        .where(
            Invoice.user_id == user_id,
            Document.status.in_(FINISHED),
            Invoice.doc_kind.is_distinct_from(REFUND),
        )
        .order_by(Invoice.created_at, Invoice.id)
    ).all()
    sightings: list[Sighting] = []
    for invoice, merchant in invoices:
        if is_cab_ride(invoice, merchant):
            sightings += cab_sightings(invoice, merchant)
        elif is_travel_booking(invoice):
            sightings += invoice_sightings(invoice, merchant)
    records = db.execute(
        select(Document.id, Document.extraction)
        .where(
            Document.user_id == user_id,
            Document.doc_kind == TRAVEL_RECORD,
            Document.status == DocumentStatus.PROCESSED.value,
        )
        .order_by(Document.created_at, Document.id)
    ).all()
    for document_id, extraction in records:
        data = (extraction or {}).get("data")
        if isinstance(data, dict):
            sightings += record_sightings(document_id, data)
    emails = db.execute(
        select(Document.id, Document.source_email).where(
            Document.id.in_({s.document_id for s in sightings})
        )
    ).all()
    sent = {document_id: _sent_at(email) for document_id, email in emails}
    for sighting in sightings:
        sighting.sent_at = sent.get(sighting.document_id)
    return sightings


@dataclass
class SyncResult:
    flights: int = 0
    created: int = 0
    deleted: int = 0


def _held_by_user(row: Flight) -> bool:
    return row.source == FlightSource.USER.value or row.user_edited


def sync_flights(db: Session, user_id: uuid.UUID) -> SyncResult:
    """Work out the user's flights from their documents again (see the module docstring). The
    caller holds the user's lock and commits."""
    found = group_sightings(load_sightings(db, user_id))
    rows = list(db.scalars(select(Flight).where(Flight.user_id == user_id)))
    links = db.execute(
        select(FlightDocument.flight_id, FlightDocument.document_id).where(
            FlightDocument.user_id == user_id
        )
    ).all()
    by_document: dict[uuid.UUID, list[uuid.UUID]] = {}
    for flight_id, document_id in links:
        by_document.setdefault(document_id, []).append(flight_id)
    by_id = {row.id: row for row in rows}
    by_key: dict[str, list[Flight]] = {}
    for held in rows:
        by_key.setdefault(held.match_key, []).append(held)
    claimed: set[uuid.UUID] = set()
    wanted: dict[uuid.UUID, set[uuid.UUID]] = {}
    result = SyncResult()

    for flight in found:
        values = flight.values()
        key = flight.sightings[0].key()
        linked = [
            by_id[flight_id]
            for document_id in sorted(flight.document_ids())
            for flight_id in by_document.get(document_id, [])
            if flight_id in by_id
        ]
        same = [*linked, *by_key.get(key, [])]
        candidates = [r for r in same if r.match_key == key and r.id not in claimed]
        row = candidates[0] if candidates else None
        if row is None:
            row = Flight(user_id=user_id, source=FlightSource.AUTO.value, match_key=key, **values)
            db.add(row)
            db.flush()
            result.created += 1
        elif not _held_by_user(row):
            for name, value in values.items():
                if getattr(row, name) != value:
                    setattr(row, name, value)
        claimed.add(row.id)
        wanted[row.id] = flight.document_ids()

    for row in rows:
        if row.id in claimed:
            continue
        if _held_by_user(row):
            wanted[row.id] = set()  # kept, with no documents now
        else:
            db.delete(row)
            result.deleted += 1
    db.flush()

    have: set[tuple[uuid.UUID, uuid.UUID]] = {(f, d) for f, d in links if f in wanted}
    want = {(f, d) for f, documents in wanted.items() for d in documents}
    for flight_id, document_id in have - want:
        db.execute(
            delete(FlightDocument).where(
                FlightDocument.flight_id == flight_id, FlightDocument.document_id == document_id
            )
        )
    for flight_id, document_id in sorted(want - have):
        db.add(FlightDocument(flight_id=flight_id, document_id=document_id, user_id=user_id))
    db.flush()
    result.flights = len(wanted)
    return result


def resync(user_id: uuid.UUID) -> None:
    """`sync_flights` in a session of its own, committed. Called when a document finishes."""
    with user_session(user_id) as db:
        user_lock(db, user_id)
        sync_flights(db, user_id)
        db.commit()


def resync_all() -> SyncResult:
    """`sync_flights` for every user (the nightly job and `make sync-flights`). One user's error is
    logged and the others still run."""
    with get_sessionmaker()() as db:
        user_ids = list(db.scalars(select(User.id).order_by(User.created_at)))
    total = SyncResult()
    for user_id in user_ids:
        try:
            with user_session(user_id) as db:
                user_lock(db, user_id)
                result = sync_flights(db, user_id)
                db.commit()
        except Exception:
            log.exception("could not sync the flights of a user")
            continue
        total.flights += result.flights
        total.created += result.created
        total.deleted += result.deleted
    return total

"""Trips grouped from a user's invoices (S-22.3, architecture §11).

**Anchors** are the travel bookings that count (`is_travel_booking`, not a refund, counting in
totals: of a booking's documents only the one that counts, S-22.2). Each one gives a window and a
destination from its travel category fields:

- a flight (or train, bus, package…) from its `segments`: the first departure to the last arrival
  (else departure). The destination is where the longest stay between two legs begins; with no
  dates to tell, the middle leg's arrival (one way: the last arrival). Airport codes become cities
  through `airports.json`; anything else is shown as printed.
- a hotel from `check_in` to `check_out`, in `hotel_city` (country: the invoice's).

Anchors whose windows overlap or are a day apart are one trip. Its destination is its hotel's city
when it has one, else the flight's.

**Local spend** inside a trip's dates joins it, by its spend day (the invoice date, else the upload
day). On a trip abroad: an invoice in the destination country, in another currency than the home
currency, or a ride or a meal that isn't in the home country. On a domestic trip: rides and meals
only. Bills paid from anywhere never join: subscriptions, utility bills and online orders. Home is
`users.home_country`, else the country of most of the user's invoices. A ride is an
invoice whose lines are mostly "Fuel and transport" (not a fuel station); a meal is dining
(`app.insights.dining`): a restaurant's, or one whose lines are mostly dining. A refund follows
the purchase it refunds.

**Keeping the user's edits** (`group_trips` is run again whenever a document finishes or is
deleted, and nightly): a cluster keeps the trip that already holds its anchors (its id and name).
Rows the user added, split or merged (`source = user`) and rows they took out (`excluded`) are
never moved; on a trip the user merged or split (`user_edited`) its dates stay and nothing is
removed, but new spend inside its dates still joins. Other auto rows follow the rules: added,
moved or removed. A trip with no rows left is deleted. Running it twice changes nothing.
"""

import datetime as dt
import json
import logging
import re
import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import cache
from itertools import pairwise
from pathlib import Path
from typing import Any

from sqlalchemy import Date, and_, cast, func, select
from sqlalchemy.orm import Session

from app.categorise.nature import is_travel_booking
from app.db import get_sessionmaker, user_session
from app.documents.screenshots import FINISHED, user_lock
from app.insights.dining import is_dining, mostly
from app.ledger import SPEND_LEDGER, Kind
from app.models import (
    Category,
    Document,
    Invoice,
    LineItem,
    PurchaseNature,
    Transaction,
    Trip,
    TripItem,
    TripItemSource,
    TripRole,
    User,
)
from app.models.invoice import REFUND

log = logging.getLogger(__name__)

AIRPORTS_FILE = Path(__file__).with_name("airports.json")
HOME_CURRENCY = {"AE": "AED", "IN": "INR"}
RIDES_CATEGORY = "fuel and transport"  # top-level category of rides, taxis and parking
FUEL = "fuel"  # invoice category of fuel stations: never a ride
# Bills paid from anywhere, never spend on a trip: subscriptions, utilities, online orders.
REMOTE_CATEGORIES = frozenset({"subscription", "utility", "ecommerce"})
REMOTE_LINE_CATEGORIES = frozenset({"subscriptions", "utilities and telecom"})
HOTEL = "hotel"
# Anchors this many days apart or closer are one trip.
JOIN_GAP = dt.timedelta(days=1)
_CODE = re.compile(r"^[A-Z]{3}$")


@cache
def airports() -> dict[str, tuple[str, str]]:
    """IATA code → (city, country)."""
    data: dict[str, list[str]] = json.loads(AIRPORTS_FILE.read_text(encoding="utf-8"))
    return {code: (city, country) for code, (city, country) in data.items()}


def place(value: str | None) -> tuple[str | None, str | None]:
    """The city and country of a printed place: an airport code, else the place as printed."""
    if not value or not value.strip():
        return None, None
    text = value.strip()
    if _CODE.match(text.upper()) and text.upper() in airports():
        return airports()[text.upper()]
    if _CODE.match(text):
        return text, None  # an airport we don't know: its code
    return text.title() if text.isupper() else text, None


def _date(value: Any) -> dt.date | None:
    if not isinstance(value, str):
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


@dataclass(frozen=True)
class Window:
    start: dt.date
    end: dt.date

    def union(self, other: "Window") -> "Window":
        return Window(min(self.start, other.start), max(self.end, other.end))

    def holds(self, day: dt.date) -> bool:
        return self.start <= day <= self.end


@dataclass(frozen=True)
class Anchor:
    invoice_id: uuid.UUID
    role: TripRole
    window: Window
    city: str | None
    country: str | None


def _segments_destination(segments: Sequence[dict[str, Any]]) -> str | None:
    if len(segments) == 1:
        return segments[0].get("destination")
    first_origin = segments[0].get("origin")
    if segments[-1].get("destination") != first_origin:
        return segments[-1].get("destination")  # one way, perhaps with a change
    longest: tuple[int, int] | None = None  # (days until the next leg, leg index)
    for index, (leg, after) in enumerate(pairwise(segments)):
        arrived = _date(leg.get("arrival_date")) or _date(leg.get("departure_date"))
        leaves = _date(after.get("departure_date"))
        if arrived and leaves and (longest is None or (leaves - arrived).days > longest[0]):
            longest = ((leaves - arrived).days, index)
    if longest is not None:
        return segments[longest[1]].get("destination")
    return segments[(len(segments) - 1) // 2].get("destination")


def anchor_of(invoice: Invoice) -> Anchor | None:
    """The invoice's window, role and destination as a travel booking; None without dates."""
    fields = (invoice.extras or {}).get("category_fields") or {}
    if not isinstance(fields, dict):
        return None
    booking_type = fields.get("booking_type")
    windows: list[Window] = []
    city = country = None

    segments = [s for s in fields.get("segments") or [] if isinstance(s, dict)]
    dated = [s for s in segments if _date(s.get("departure_date"))]
    if dated:
        start = _date(dated[0].get("departure_date"))
        last = dated[-1]
        end = _date(last.get("arrival_date")) or _date(last.get("departure_date"))
        if start and end:
            windows.append(Window(start, max(start, end)))
            city, country = place(_segments_destination(dated))

    check_in, check_out = _date(fields.get("check_in")), _date(fields.get("check_out"))
    is_hotel = booking_type == HOTEL or (
        not segments and (check_in or invoice.doc_kind == "hotel_booking")
    )
    if check_in:
        windows.append(Window(check_in, max(check_in, check_out or check_in)))
        hotel_city, hotel_country = place(fields.get("hotel_city"))
        if hotel_city and (is_hotel or city is None):
            city, country = hotel_city, hotel_country or invoice.country

    if not windows:
        return None
    window = windows[0]
    for other in windows[1:]:
        window = window.union(other)
    role = TripRole.HOTEL if is_hotel else TripRole.FLIGHT
    return Anchor(invoice.id, role, window, city, country)


@dataclass
class Cluster:
    anchors: list[Anchor]
    window: Window

    @property
    def destination(self) -> tuple[str | None, str | None]:
        hotels = [a for a in self.anchors if a.role == TripRole.HOTEL and a.city]
        if hotels:
            stay = max(
                hotels, key=lambda a: (a.window.end - a.window.start, -a.window.start.toordinal())
            )
            return stay.city, stay.country or self._flight_country()
        for anchor in self.anchors:
            if anchor.city:
                return anchor.city, anchor.country
        return None, None

    def _flight_country(self) -> str | None:
        return next((a.country for a in self.anchors if a.country), None)


def cluster(anchors: Iterable[Anchor]) -> list[Cluster]:
    """Anchors whose windows overlap or are `JOIN_GAP` apart, as trips in date order."""
    clusters: list[Cluster] = []
    for anchor in sorted(anchors, key=lambda a: (a.window.start, a.window.end, str(a.invoice_id))):
        last = clusters[-1] if clusters else None
        if last and anchor.window.start <= last.window.end + JOIN_GAP:
            last.anchors.append(anchor)
            last.window = last.window.union(anchor.window)
        else:
            clusters.append(Cluster([anchor], anchor.window))
    return clusters


@dataclass
class Spend:
    """One counting purchase, as grouping sees it: an invoice, or statement-only spend."""

    key: uuid.UUID  # the invoice, or the transaction
    day: dt.date
    country: str | None
    currency: str | None
    invoice: Invoice | None = None  # None: a statement row
    ride: bool = False
    meal: bool = False
    remote: bool = False  # a subscription, utility bill or online order


@dataclass(frozen=True)
class Home:
    country: str | None
    currency: str | None


def is_local(spend: Spend, home: Home, destination_country: str | None) -> bool:
    """Whether `spend`, dated inside a trip, is spend on that trip (see the module docstring)."""
    if spend.remote:
        return False
    abroad = destination_country is None or destination_country != home.country
    if not abroad:
        return spend.ride or spend.meal
    if destination_country and spend.country == destination_country:
        return True
    if home.currency and spend.currency and spend.currency != home.currency:
        return True
    return (spend.ride or spend.meal) and spend.country != home.country


def _top_categories(db: Session) -> dict[uuid.UUID, str]:
    """Category id → its top-level category's name, case-folded."""
    rows = db.execute(select(Category.id, Category.parent_id, Category.name)).all()
    by_id = {row.id: row for row in rows}
    top: dict[uuid.UUID, str] = {}
    for row in rows:
        node = row
        while node.parent_id is not None and node.parent_id in by_id:
            node = by_id[node.parent_id]
        top[row.id] = node.name.casefold()
    return top


def load_spend(db: Session, user_id: uuid.UUID) -> list[Spend]:
    """The user's invoices that count, with their spend day, ride and meal flags, then their
    statement-only spend (`load_statement_spend`)."""
    uploaded_day = cast(func.timezone("UTC", Document.created_at), Date)
    rows = db.execute(
        select(Invoice, func.coalesce(Invoice.date, uploaded_day))
        .join(
            Document, and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id)
        )
        .where(
            Invoice.user_id == user_id,
            Document.status.in_(FINISHED),
            Invoice.counts_in_totals.is_(True),
        )
        .order_by(Document.created_at, Invoice.id)
    ).all()
    invoices = {invoice.id: (invoice, day) for invoice, day in rows}
    lines: dict[uuid.UUID, list[LineItem]] = {key: [] for key in invoices}
    if invoices:
        for line in db.scalars(select(LineItem).where(LineItem.invoice_id.in_(list(invoices)))):
            lines[line.invoice_id].append(line)
    top = _top_categories(db)
    spend: list[Spend] = []
    for invoice_id, (invoice, day) in invoices.items():
        category = (invoice.extras or {}).get("category")
        own = lines[invoice_id]
        ride = category != FUEL and mostly(
            own,
            lambda line: (
                line.category_id is not None and top.get(line.category_id) == RIDES_CATEGORY
            ),
        )
        meal = is_dining(category, own)
        remote = (
            category in REMOTE_CATEGORIES
            or invoice.doc_kind == "subscription"
            or mostly(
                own,
                lambda line: (
                    line.category_id is not None
                    and top.get(line.category_id) in REMOTE_LINE_CATEGORIES
                ),
            )
        )
        spend.append(
            Spend(
                invoice.id,
                day,
                invoice.country,
                invoice.currency,
                invoice,
                ride=ride,
                meal=meal,
                remote=remote,
            )
        )
    return spend + load_statement_spend(db, user_id, top)


def load_statement_spend(db: Session, user_id: uuid.UUID, top: dict[uuid.UUID, str]) -> list[Spend]:
    """The user's statement-only spend (S-29.1, the spend ledger's `statement` lines that add to
    spend). Its country is the merchant's as the bank printed it, its currency the foreign one
    when printed (else the account's). A ride is a row under "Fuel and transport" (a bank row
    can't tell a fuel station apart), a meal one whose category's purchase type is dining, and a
    bill paid from anywhere one under "Subscriptions" or "Utilities and telecom"."""
    ledger = SPEND_LEDGER.c
    rows = db.execute(
        select(
            ledger.txn_id,
            ledger.day,
            Transaction.merchant_country,
            func.coalesce(Transaction.foreign_currency, Transaction.currency),
            Transaction.category_id,
        )
        .join(
            Transaction,
            and_(Transaction.id == ledger.txn_id, Transaction.user_id == ledger.user_id),
        )
        .where(
            ledger.user_id == user_id,
            ledger.kind == Kind.STATEMENT.value,
            ledger.aed > 0,
        )
        .order_by(ledger.day, ledger.created_at, ledger.txn_id)
    ).all()
    if not rows:
        return []
    dining = set(
        db.scalars(
            select(Category.id).where(
                Category.default_purchase_nature == PurchaseNature.DINING.value
            )
        )
    )
    spend = []
    for txn_id, day, country, currency, category_id in rows:
        group = top.get(category_id) if category_id is not None else None
        spend.append(
            Spend(
                txn_id,
                day,
                country,
                currency,
                ride=group == RIDES_CATEGORY,
                meal=category_id in dining,
                remote=group in REMOTE_LINE_CATEGORIES,
            )
        )
    return spend


def home_of(db: Session, user_id: uuid.UUID, spend: Sequence[Spend]) -> Home:
    country = db.scalar(select(User.home_country).where(User.id == user_id))
    if not country:
        counts = Counter(s.country for s in spend if s.invoice is not None and s.country)
        country = counts.most_common(1)[0][0] if counts else None
    return Home(country, HOME_CURRENCY.get(country or ""))


def _held(row: TripItem) -> uuid.UUID:
    """What a trip item holds: its invoice, or its transaction."""
    held = row.invoice_id if row.invoice_id is not None else row.txn_id
    if held is None:  # never: the table's check constraint
        raise ValueError("a trip item holds neither an invoice nor a transaction")
    return held


@dataclass
class _Target:
    trip: Trip
    window: Window
    country: str | None
    roles: dict[uuid.UUID, TripRole] = field(default_factory=dict)


def group_trips(db: Session, user_id: uuid.UUID) -> None:
    """Group the user's trips again (see the module docstring). `db` is scoped to the user; the
    caller commits."""
    spend = load_spend(db, user_id)
    home = home_of(db, user_id, spend)
    by_id = {s.key: s for s in spend}

    anchors: list[Anchor] = []
    for s in spend:
        if s.invoice is not None and s.invoice.doc_kind != REFUND and is_travel_booking(s.invoice):
            found = anchor_of(s.invoice)
            if found:
                anchors.append(found)
    anchor_ids = {a.invoice_id for a in anchors}

    trips = {t.id: t for t in db.scalars(select(Trip).where(Trip.user_id == user_id))}
    # Items by what they hold: an invoice or a transaction.
    rows = {_held(r): r for r in db.scalars(select(TripItem).where(TripItem.user_id == user_id))}

    # Each cluster keeps the trip holding most of its anchors; an edited trip may take several.
    targets: dict[uuid.UUID, _Target] = {}
    for group in cluster(anchors):
        held = Counter(rows[a.invoice_id].trip_id for a in group.anchors if a.invoice_id in rows)
        trip = None
        for trip_id, _ in sorted(
            held.items(), key=lambda kv: (-kv[1], trips[kv[0]].created_at, str(kv[0]))
        ):
            candidate = trips[trip_id]
            if candidate.user_edited or trip_id not in targets:
                trip = candidate
                break
        free = [a for a in group.anchors if a.invoice_id not in rows]
        if trip is None:
            if not free:
                continue  # every anchor is placed by the user elsewhere or taken out
            trip = Trip(user_id=user_id, start_date=group.window.start, end_date=group.window.end)
            db.add(trip)
            db.flush()
            trips[trip.id] = trip
        city, country = group.destination
        if not trip.user_edited:
            trip.start_date, trip.end_date = group.window.start, group.window.end
            trip.destination, trip.destination_country = city, country
        target = targets.get(trip.id) or _Target(
            trip, Window(trip.start_date, trip.end_date), trip.destination_country
        )
        target.roles.update({a.invoice_id: a.role for a in group.anchors})
        targets[trip.id] = target
    # Edited trips no cluster matched still take new spend inside their dates.
    for trip in trips.values():
        if trip.user_edited and trip.id not in targets:
            targets[trip.id] = _Target(
                trip, Window(trip.start_date, trip.end_date), trip.destination_country
            )

    # Where each purchase belongs by the rules: anchors first, then local spend, then refunds.
    wanted: dict[uuid.UUID, tuple[uuid.UUID, TripRole]] = {}
    for target in targets.values():
        for invoice_id, role in target.roles.items():
            wanted[invoice_id] = (target.trip.id, role)
    ordered = sorted(targets.values(), key=lambda t: (t.window.start, str(t.trip.id)))
    for s in spend:
        if s.invoice is not None and (
            s.key in anchor_ids or s.invoice.doc_kind == REFUND or is_travel_booking(s.invoice)
        ):
            continue
        for target in ordered:
            if target.window.holds(s.day) and is_local(s, home, target.country):
                wanted[s.key] = (target.trip.id, TripRole.LOCAL)
                break
    for s in spend:
        if s.invoice is None:
            continue
        refunded = s.invoice.linked_invoice_id
        if s.invoice.doc_kind == REFUND and refunded is not None:
            place_of = wanted.get(refunded)
            row = rows.get(refunded)
            if row is not None and not row.excluded:
                place_of = (row.trip_id, TripRole(row.role))
            if place_of is not None:
                wanted[s.key] = place_of

    # Apply: user rows and taken-out rows stay; edited trips lose nothing.
    for key, row in list(rows.items()):
        if row.source == TripItemSource.USER.value or row.excluded:
            continue
        trip = trips.get(row.trip_id)
        if trip is not None and trip.user_edited:
            continue
        goal = wanted.get(key)
        if goal is None or key not in by_id:
            db.delete(row)
            del rows[key]
        elif (row.trip_id, row.role) != (goal[0], goal[1].value):
            row.trip_id, row.role = goal[0], goal[1].value
    for key, (trip_id, role) in wanted.items():
        if key not in rows:
            from_statement = by_id[key].invoice is None
            row = TripItem(
                user_id=user_id,
                trip_id=trip_id,
                invoice_id=None if from_statement else key,
                txn_id=key if from_statement else None,
                role=role.value,
                source=TripItemSource.AUTO.value,
            )
            db.add(row)
            rows[key] = row
    db.flush()

    held_trips = set(db.scalars(select(TripItem.trip_id).where(TripItem.user_id == user_id)))
    for trip in trips.values():
        if trip.id not in held_trips:
            db.delete(trip)
    db.flush()


def regroup(user_id: uuid.UUID) -> None:
    """`group_trips` in a session of its own, committed. Called when a document finishes."""
    with user_session(user_id) as db:
        user_lock(db, user_id)
        group_trips(db, user_id)
        db.commit()


def regroup_all() -> int:
    """`group_trips` for every user (the nightly job). Returns how many users were grouped."""
    with get_sessionmaker()() as db:
        user_ids = list(db.scalars(select(User.id).order_by(User.created_at)))
    done = 0
    for user_id in user_ids:
        try:
            regroup(user_id)
            done += 1
        except Exception:
            log.exception("could not group the trips of a user")
    return done

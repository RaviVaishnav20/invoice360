"""The user's changes to trips (S-22.3): rename, merge, split, and add or take out items.

Grouping (`app.trips.grouping`) keeps these: a renamed trip keeps its name, merged and split trips
are marked `user_edited` (their dates stay, nothing is removed from them), items the user placed
are `source = user` and items taken out stay `excluded`. Every function works in the caller's
session, scoped to the user; the caller commits.
"""

import datetime as dt
import uuid
from collections.abc import Sequence

from sqlalchemy import Date, and_, cast, func, or_, select
from sqlalchemy.orm import Session

from app.categorise.nature import is_travel_booking
from app.models import Document, Invoice, Transaction, Trip, TripItem, TripItemSource, TripRole
from app.models.invoice import REFUND
from app.trips.grouping import Window, anchor_of

NAME_MAX = 200


class TripEditError(ValueError):
    """A change that can't be made, with a message for the user."""


def rename(trip: Trip, name: str | None) -> None:
    """Set the trip's name; empty puts the default (its destination) back."""
    cleaned = (name or "").strip()
    if len(cleaned) > NAME_MAX:
        raise TripEditError(f"Keep the name to {NAME_MAX} characters.")
    trip.name = cleaned or None


def _rows(db: Session, trip_id: uuid.UUID) -> list[TripItem]:
    return list(db.scalars(select(TripItem).where(TripItem.trip_id == trip_id)))


def merge(db: Session, trips: Sequence[Trip]) -> Trip:
    """Merge `trips` into the one that starts first, which keeps its destination, and its name
    (else the first name among the others)."""
    if len({t.id for t in trips}) < 2:
        raise TripEditError("Choose at least two trips to merge.")
    ordered = sorted(trips, key=lambda t: (t.start_date, t.created_at, str(t.id)))
    target, others = ordered[0], ordered[1:]
    for other in others:
        for row in _rows(db, other.id):
            row.trip_id = target.id
        target.start_date = min(target.start_date, other.start_date)
        target.end_date = max(target.end_date, other.end_date)
        if target.name is None and other.name:
            target.name = other.name
    db.flush()
    for other in others:
        db.delete(other)
    target.user_edited = True
    db.flush()
    return target


def _window(db: Session, items: Sequence[TripItem]) -> tuple[Window, str | None, str | None]:
    """The dates and destination of a set of items: their bookings' when they have any, else the
    items' spend days (a statement row's: its date)."""
    uploaded_day = cast(func.timezone("UTC", Document.created_at), Date)
    invoice_ids = [r.invoice_id for r in items if r.invoice_id is not None]
    txn_ids = [r.txn_id for r in items if r.txn_id is not None]
    rows = db.execute(
        select(Invoice, func.coalesce(Invoice.date, uploaded_day))
        .join(
            Document, and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id)
        )
        .where(Invoice.id.in_(invoice_ids))
    ).all()
    txn_days = [
        day
        for day in db.scalars(
            select(func.coalesce(Transaction.txn_date, Transaction.post_date)).where(
                Transaction.id.in_(txn_ids)
            )
        )
        if day is not None
    ]
    window: Window | None = None
    city = country = None
    for invoice, _ in rows:
        found = anchor_of(invoice) if is_travel_booking(invoice) else None
        if found is not None:
            window = found.window if window is None else window.union(found.window)
            if found.city and (city is None or found.role == TripRole.HOTEL):
                city, country = found.city, found.country
    if window is None:
        days: list[dt.date] = [day for _, day in rows] + txn_days
        window = Window(min(days), max(days))
    return window, city, country


def split(db: Session, trip: Trip, item_ids: Sequence[uuid.UUID]) -> Trip:
    """Move the given items of `trip` (by their invoice or transaction) to a new trip. Both
    become `user_edited`."""
    wanted = set(item_ids)
    rows = _rows(db, trip.id)
    moving = [r for r in rows if _holds(r, wanted) and not r.excluded]
    staying = [r for r in rows if not _holds(r, wanted) and not r.excluded]
    if not moving or len(moving) != len(wanted):
        raise TripEditError("Choose items of this trip to move.")
    if not staying:
        raise TripEditError("Leave at least one item on this trip.")

    window, city, country = _window(db, moving)
    new = Trip(
        user_id=trip.user_id,
        destination=city or trip.destination,
        destination_country=country or (trip.destination_country if city is None else None),
        start_date=window.start,
        end_date=window.end,
        user_edited=True,
    )
    db.add(new)
    db.flush()
    for row in moving:
        row.trip_id = new.id
        row.source = TripItemSource.USER.value

    left, left_city, left_country = _window(db, staying)
    trip.start_date, trip.end_date = left.start, left.end
    if left_city:
        trip.destination, trip.destination_country = left_city, left_country
    trip.user_edited = True
    db.flush()
    return new


def _role(db: Session, invoice: Invoice) -> TripRole:
    if invoice.doc_kind == REFUND and invoice.linked_invoice_id is not None:
        refunded = db.scalar(
            select(TripItem).where(TripItem.invoice_id == invoice.linked_invoice_id)
        )
        if refunded is not None:
            return TripRole(refunded.role)
    if is_travel_booking(invoice):
        found = anchor_of(invoice)
        if found is not None:
            return found.role
    return TripRole.LOCAL


def add_item(db: Session, trip: Trip, invoice: Invoice) -> TripItem:
    """Put the invoice on `trip`: moved from another trip, or back after being taken out."""
    row = db.scalar(select(TripItem).where(TripItem.invoice_id == invoice.id))
    if row is None:
        row = TripItem(user_id=trip.user_id, invoice_id=invoice.id)
        db.add(row)
    row.trip_id = trip.id
    row.role = _role(db, invoice).value
    row.source = TripItemSource.USER.value
    row.excluded = False
    db.flush()
    return row


def add_txn_item(db: Session, trip: Trip, txn: Transaction) -> TripItem:
    """Put a statement row on `trip` as local spend: moved from another trip, or back after being
    taken out (S-29.1)."""
    row = db.scalar(select(TripItem).where(TripItem.txn_id == txn.id))
    if row is None:
        row = TripItem(user_id=trip.user_id, txn_id=txn.id)
        db.add(row)
    row.trip_id = trip.id
    row.role = TripRole.LOCAL.value
    row.source = TripItemSource.USER.value
    row.excluded = False
    db.flush()
    return row


def _holds(row: TripItem, ids: set[uuid.UUID]) -> bool:
    return row.invoice_id in ids or row.txn_id in ids


def remove_item(db: Session, trip: Trip, item_id: uuid.UUID) -> bool:
    """Take the invoice or statement row out of `trip`; grouping won't add it back. False if it
    isn't on it."""
    row = db.scalar(
        select(TripItem).where(
            TripItem.trip_id == trip.id,
            or_(TripItem.invoice_id == item_id, TripItem.txn_id == item_id),
        )
    )
    if row is None or row.excluded:
        return False
    row.excluded = True
    db.flush()
    return True

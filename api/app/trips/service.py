"""Trip totals, worked out on read (S-22.3, architecture §11).

A trip's total is the AED amounts of its items that count as spend, as the Overview counts them
(the spend ledger, S-29.1): an invoice whose document is processed or needs review, that counts in
totals (of a booking's documents, the one that counts) and has an AED amount, at what was charged
for it (its FX and bank fees added); and statement-only spend, as the ledger counts it. Refunds
are negative, so they lower it. The split is by each item's role: flights, hotel and local. Items
the user took out (`excluded`) never count; the user still sees them, to put them back.

Display amounts use each invoice's own spend day, like the Overview. During an admin's "view as"
the same reads use the admin spending views (`source.views`), which hold no taken-out items.
"""

import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, Date, Select, and_, cast, func, literal, select
from sqlalchemy.orm import Session

from app.admin import views
from app.admin.views import Source
from app.fx.convert import DisplayConverter
from app.ledger import SPEND_LEDGER, Kind
from app.models import Document, Invoice, TripItem, TripRole
from app.overview.service import INCLUDED, Money


@dataclass
class Item:
    invoice_id: uuid.UUID | None  # None: statement-only spend
    txn_id: uuid.UUID | None  # the statement row, for statement-only spend
    role: TripRole
    day: dt.date
    merchant: str | None
    doc_kind: str | None
    currency: str | None
    amount: Decimal | None  # as printed, in `currency`
    money: Money | None  # None: no AED amount yet
    excluded: bool


@dataclass
class TripSummary:
    id: uuid.UUID
    name: str | None
    destination: str | None
    destination_country: str | None
    start_date: dt.date
    end_date: dt.date
    total: Money = field(default_factory=Money)
    flights: Money = field(default_factory=Money)
    hotel: Money = field(default_factory=Money)
    local: Money = field(default_factory=Money)
    items: int = 0
    not_converted: int = 0  # items without an AED amount, left out of the total


@dataclass
class TripDetail:
    summary: TripSummary
    items: list[Item]


def _item_rows(source: Source, user_id: uuid.UUID, trip_ids: Sequence[uuid.UUID]) -> Select[Any]:
    items = source.trip_items.c
    merchants = source.merchants.c
    if source.views:
        v = views.INVOICES.c
        seen = views.LEDGER.c
        view_fees = (
            select(seen.invoice_id, func.sum(seen.aed).label("fee"))
            .where(
                seen.user_id == user_id,
                seen.kind == Kind.FX_FEE.value,
                seen.invoice_id.is_not(None),
            )
            .group_by(seen.invoice_id)
            .subquery("fees")
        )
        query = (
            select(
                items.trip_id,
                items.invoice_id,
                items.role,
                v.spend_day.label("day"),
                merchants.name.label("merchant"),
                v.doc_kind,
                v.currency,
                v.grand_total,
                (v.grand_total_aed + func.coalesce(view_fees.c.fee, 0)).label("grand_total_aed"),
                v.created_at,
            )
            .select_from(source.trip_items)
            .join(views.INVOICES, and_(v.id == items.invoice_id, v.user_id == items.user_id))
            .outerjoin(view_fees, view_fees.c.invoice_id == v.id)
            .outerjoin(source.merchants, merchants.id == v.merchant_id)
            .where(v.document_status.in_(INCLUDED), v.counts_in_totals.is_(True))
        )
    else:
        uploaded_day = cast(func.timezone("UTC", Document.created_at), Date)
        ledger = SPEND_LEDGER.c
        fees = (
            select(ledger.invoice_id, func.sum(ledger.aed).label("fee"))
            .where(ledger.user_id == user_id, ledger.kind == Kind.FX_FEE.value)
            .group_by(ledger.invoice_id)
            .subquery("fees")
        )
        query = (
            select(
                items.trip_id,
                items.invoice_id,
                items.role,
                func.coalesce(Invoice.date, uploaded_day).label("day"),
                merchants.name.label("merchant"),
                Invoice.doc_kind,
                Invoice.currency,
                Invoice.grand_total,
                (Invoice.grand_total_aed + func.coalesce(fees.c.fee, 0)).label("grand_total_aed"),
                Invoice.created_at,
                items.excluded,
            )
            .select_from(source.trip_items)
            .join(Invoice, and_(Invoice.id == items.invoice_id, Invoice.user_id == items.user_id))
            .outerjoin(fees, fees.c.invoice_id == Invoice.id)
            .join(
                Document,
                and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
            )
            .outerjoin(source.merchants, merchants.id == Invoice.merchant_id)
            .where(Document.status.in_(INCLUDED), Invoice.counts_in_totals.is_(True))
        )
    return query.where(items.user_id == user_id, items.trip_id.in_(list(trip_ids)))


def _statement_item_rows(
    source: Source, user_id: uuid.UUID, trip_ids: Sequence[uuid.UUID]
) -> Select[*tuple[Any, ...]]:
    """Trip items of statement-only spend, as the spend ledger counts them (S-29.1). During
    "view as" from the admin views (S-29.4), which hold no taken-out items."""
    excluded: ColumnElement[bool]
    if source.views:
        items = source.trip_items.c
        ledger = views.LEDGER.c
        relation, key, excluded = views.LEDGER, items.line_id, literal(False)
    else:
        items = TripItem.__table__.c
        ledger = SPEND_LEDGER.c
        relation, key, excluded = SPEND_LEDGER, items.txn_id, items.excluded
    query: Select[*tuple[Any, ...]] = (
        select(
            items.trip_id,
            key.label("txn_id"),
            items.role,
            ledger.day,
            ledger.merchant,
            literal(None).label("doc_kind"),
            ledger.currency,
            ledger.amount.label("grand_total"),
            ledger.aed.label("grand_total_aed"),
            ledger.created_at,
            excluded.label("excluded"),
        )
        .select_from(source.trip_items)
        .join(
            relation,
            and_(
                ledger.id == key,
                ledger.user_id == items.user_id,
                ledger.kind == Kind.STATEMENT.value,
            ),
        )
        .where(items.user_id == user_id, items.trip_id.in_(list(trip_ids)))
    )
    return query


def _load(
    db: Session,
    user_id: uuid.UUID,
    display_currency: str,
    source: Source,
    trip_id: uuid.UUID | None = None,
) -> tuple[list[TripSummary], dict[uuid.UUID, list[Item]]]:
    t = source.trips.c
    query = select(
        t.id, t.name, t.destination, t.destination_country, t.start_date, t.end_date
    ).where(t.user_id == user_id)
    if trip_id is not None:
        query = query.where(t.id == trip_id)
    trips = {
        row.id: TripSummary(
            id=row.id,
            name=row.name,
            destination=row.destination,
            destination_country=row.destination_country,
            start_date=row.start_date,
            end_date=row.end_date,
        )
        for row in db.execute(query)
    }
    items: dict[uuid.UUID, list[Item]] = {key: [] for key in trips}
    if not trips:
        return [], items
    display = DisplayConverter(db, display_currency, source.fx_rates)
    rows = list(db.execute(_item_rows(source, user_id, list(trips))))
    rows += db.execute(_statement_item_rows(source, user_id, list(trips))).all()
    rows.sort(key=lambda r: (r.day, r.created_at, str(_item_id(r))))
    for row in rows:
        excluded = bool(getattr(row, "excluded", False))
        money = None
        if row.grand_total_aed is not None:
            money = Money(
                row.grand_total_aed,
                display.total(row.grand_total, row.currency, row.grand_total_aed, row.day),
            )
        role = TripRole(row.role)
        items[row.trip_id].append(
            Item(
                invoice_id=getattr(row, "invoice_id", None),
                txn_id=getattr(row, "txn_id", None),
                role=role,
                day=row.day,
                merchant=row.merchant,
                doc_kind=row.doc_kind,
                currency=row.currency,
                amount=row.grand_total,
                money=money.rounded() if money else None,  # a statement row's share isn't
                excluded=excluded,
            )
        )
        if excluded:
            continue
        summary = trips[row.trip_id]
        summary.items += 1
        if money is None:
            summary.not_converted += 1
            continue
        summary.total.add(money.aed, money.display)
        part = {
            TripRole.FLIGHT: summary.flights,
            TripRole.HOTEL: summary.hotel,
            TripRole.LOCAL: summary.local,
        }[role]
        part.add(money.aed, money.display)
    for summary in trips.values():
        for name in ("total", "flights", "hotel", "local"):
            setattr(summary, name, getattr(summary, name).rounded())
    return list(trips.values()), items


def _item_id(row: Any) -> uuid.UUID:
    found: uuid.UUID = getattr(row, "invoice_id", None) or row.txn_id
    return found


def trip_list(
    db: Session, user_id: uuid.UUID, display_currency: str, source: Source
) -> list[TripSummary]:
    """The user's trips with at least one item that counts, newest first."""
    trips, _ = _load(db, user_id, display_currency, source)
    shown = [t for t in trips if t.items > 0]
    return sorted(shown, key=lambda t: (t.start_date, t.end_date, str(t.id)), reverse=True)


def trip_detail(
    db: Session, user_id: uuid.UUID, trip_id: uuid.UUID, display_currency: str, source: Source
) -> TripDetail | None:
    trips, items = _load(db, user_id, display_currency, source, trip_id)
    if not trips:
        return None
    return TripDetail(trips[0], items[trips[0].id])


@dataclass(frozen=True)
class TripRef:
    id: uuid.UUID
    name: str | None
    destination: str | None
    start_date: dt.date
    end_date: dt.date


def trip_of_invoice(
    db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID, source: Source
) -> tuple[TripRef, bool] | None:
    """The trip the invoice is on and whether the user took it out; None when it's on none."""
    t, i = source.trips.c, source.trip_items.c
    excluded = literal(False) if source.views else i.excluded
    row = db.execute(
        select(
            t.id,
            t.name,
            t.destination,
            t.start_date,
            t.end_date,
            excluded.label("excluded"),
        )
        .select_from(source.trip_items)
        .join(source.trips, and_(t.id == i.trip_id, t.user_id == i.user_id))
        .where(i.user_id == user_id, i.invoice_id == invoice_id)
    ).first()
    if row is None:
        return None
    ref = TripRef(row.id, row.name, row.destination, row.start_date, row.end_date)
    return ref, bool(row.excluded)

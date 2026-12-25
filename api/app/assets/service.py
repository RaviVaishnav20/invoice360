"""Assets: the durable things a user owns, with their warranties (S-20.2, architecture §11, §12).

An asset is a line item that is `durable`, or that has a warranty, on an invoice that counts in
totals (its document is `processed` or `needs_review`; not an order screenshot replaced by its
invoice, nor a payment proof). An extended warranty bought as its own line is not an asset: it is
cover on the item it was bought for.

Warranty status, from the warranty that ends last (the item's own, or an extended one):

- `active`: ends more than `EXPIRING_DAYS` days from today
- `expiring`: ends within `EXPIRING_DAYS` days (today included)
- `expired`: ended before today
- `none`: the item has no warranty

Editing a warranty stores it with source `user`, which `app.warranties` never replaces. An item
marked sold or disposed keeps its row in `assets`; marking it owned again removes the row.
"""

import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from sqlalchemy import ColumnElement, and_, delete, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from app.categorise.nature import aed_rate, line_value, sole_line_total
from app.models import (
    Asset,
    AssetPhoto,
    AssetStatus,
    Category,
    Document,
    DocumentStatus,
    Invoice,
    LineItem,
    Merchant,
    Product,
    PurchaseNature,
    Warranty,
)
from app.models.invoice import REFUND
from app.models.warranty import WarrantyKind, WarrantySource
from app.warranties.service import MAX_MONTHS, add_months

EXPIRING_DAYS = 60
INCLUDED = (DocumentStatus.PROCESSED.value, DocumentStatus.NEEDS_REVIEW.value)
CENT = Decimal("0.01")
MAX_TEXT = 200


class WarrantyStatus(StrEnum):
    ACTIVE = "active"
    EXPIRING = "expiring"
    EXPIRED = "expired"
    NONE = "none"


class AssetNotFound(LookupError):
    """No asset with this id for this user."""


class BadWarranty(ValueError):
    """The warranty form can't be saved; the message says why, for the user."""


def today() -> dt.date:
    """Today in UTC, like the Overview. Tests replace it."""
    return dt.datetime.now(dt.UTC).date()


def warranty_status(ends_on: dt.date | None, on: dt.date) -> WarrantyStatus:
    if ends_on is None:
        return WarrantyStatus.NONE
    if ends_on < on:
        return WarrantyStatus.EXPIRED
    if (ends_on - on).days <= EXPIRING_DAYS:
        return WarrantyStatus.EXPIRING
    return WarrantyStatus.ACTIVE


def line_aed(line: LineItem, invoice: Invoice, line_count: int) -> Decimal | None:
    """The item's price in AED: its amount times the invoice's rate, to the cent. `line_count` is
    how many line items the invoice has (the only one is worth the invoice's total)."""
    value = line_value(line, sole_line_total(invoice, line_count))
    rate = aed_rate(invoice)
    if value is None or rate is None:
        return None
    return (value * rate).quantize(CENT, rounding=ROUND_HALF_UP)


# --- reading ---


@dataclass
class AssetRow:
    line: LineItem
    invoice: Invoice
    document: Document
    merchant: Merchant | None
    category: Category | None
    product_row: Product | None
    status: AssetStatus
    status_on: dt.date | None
    line_count: int  # line items on the invoice
    warranties: list[Warranty] = field(default_factory=list)
    photos: list[AssetPhoto] = field(default_factory=list)

    @property
    def product(self) -> str | None:
        return self.product_row.name if self.product_row else None

    @property
    def price_aed(self) -> Decimal | None:
        return line_aed(self.line, self.invoice, self.line_count)

    @property
    def price(self) -> Decimal | None:
        """In the invoice currency."""
        return line_value(self.line, sole_line_total(self.invoice, self.line_count))

    @property
    def covering(self) -> Warranty | None:
        """The warranty that ends last: it decides the status."""
        return max(self.warranties, key=lambda w: (w.ends_on, w.kind), default=None)

    def warranty(self, kind: WarrantyKind) -> Warranty | None:
        return next((w for w in self.warranties if w.kind == kind.value), None)

    @property
    def serial_no(self) -> str | None:
        standard = self.warranty(WarrantyKind.STANDARD)
        if standard is not None and standard.serial_no:
            return standard.serial_no
        return next((w.serial_no for w in self.warranties if w.serial_no), None)


def _is_asset(user_id: uuid.UUID) -> ColumnElement[bool]:
    has_warranty = exists().where(Warranty.line_item_id == LineItem.id, Warranty.user_id == user_id)
    return and_(
        LineItem.user_id == user_id,
        LineItem.parent_line_id.is_(None),
        or_(LineItem.purchase_nature == PurchaseNature.DURABLE.value, has_warranty),
        Invoice.counts_in_totals.is_(True),
        Invoice.doc_kind.is_distinct_from(REFUND),  # items given back (S-22.2)
        Document.status.in_(INCLUDED),
    )


def _rows(db: Session, user_id: uuid.UUID, line_id: uuid.UUID | None = None) -> list[AssetRow]:
    siblings = aliased(LineItem)
    line_count = (
        select(func.count())
        .where(siblings.invoice_id == LineItem.invoice_id, siblings.user_id == user_id)
        .scalar_subquery()
    )
    query = (
        select(LineItem, Invoice, Document, Merchant, Category, Product, Asset, line_count)
        .join(Invoice, and_(Invoice.id == LineItem.invoice_id, Invoice.user_id == user_id))
        .join(Document, and_(Document.id == Invoice.document_id, Document.user_id == user_id))
        .outerjoin(Merchant, Merchant.id == Invoice.merchant_id)
        .outerjoin(Category, Category.id == LineItem.category_id)
        .outerjoin(Product, Product.id == LineItem.product_id)
        .outerjoin(Asset, and_(Asset.line_item_id == LineItem.id, Asset.user_id == user_id))
        .where(_is_asset(user_id))
        .order_by(Invoice.date.desc().nulls_last(), Invoice.created_at.desc(), LineItem.line_no)
    )
    if line_id is not None:
        query = query.where(LineItem.id == line_id)
    rows = [
        AssetRow(
            line=line,
            invoice=invoice,
            document=document,
            merchant=merchant,
            category=category,
            product_row=product,
            status=AssetStatus(asset.status) if asset else AssetStatus.OWNED,
            status_on=asset.status_on if asset else None,
            line_count=count,
        )
        for line, invoice, document, merchant, category, product, asset, count in db.execute(query)
    ]
    by_line = {row.line.id: row for row in rows}
    if not by_line:
        return rows
    warranties = db.scalars(
        select(Warranty)
        .where(Warranty.user_id == user_id, Warranty.line_item_id.in_(by_line))
        .order_by(Warranty.kind.desc())  # standard first
    )
    for warranty in warranties:
        by_line[warranty.line_item_id].warranties.append(warranty)
    if line_id is not None:
        photos = db.scalars(
            select(AssetPhoto)
            .where(AssetPhoto.user_id == user_id, AssetPhoto.line_item_id == line_id)
            .order_by(AssetPhoto.created_at, AssetPhoto.id)
        )
        by_line[line_id].photos.extend(photos)
    return rows


def list_assets(db: Session, user_id: uuid.UUID) -> list[AssetRow]:
    """Every asset of the user, newest purchase first."""
    return _rows(db, user_id)


def get_asset(db: Session, user_id: uuid.UUID, line_id: uuid.UUID) -> AssetRow:
    rows = _rows(db, user_id, line_id)
    if not rows:
        raise AssetNotFound(line_id)
    return rows[0]


# --- editing ---


@dataclass(frozen=True)
class WarrantyForm:
    period_months: int
    starts_on: dt.date
    provider: str | None = None
    serial_no: str | None = None
    return_by: dt.date | None = None


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    value = " ".join(value.split())
    if len(value) > MAX_TEXT:
        raise BadWarranty(f"Keep it under {MAX_TEXT} characters.")
    return value or None


def save_warranty(
    db: Session, user_id: uuid.UUID, line_id: uuid.UUID, kind: WarrantyKind, form: WarrantyForm
) -> AssetRow:
    """Store the item's warranty of `kind` as the user gave it (source `user`). The caller
    commits."""
    row = get_asset(db, user_id, line_id)
    if not 0 < form.period_months <= MAX_MONTHS:
        raise BadWarranty(f"The period must be 1 to {MAX_MONTHS} months.")
    values = {
        "invoice_id": row.invoice.id,
        "source": WarrantySource.USER.value,
        "period_months": form.period_months,
        "starts_on": form.starts_on,
        "ends_on": add_months(form.starts_on, form.period_months),
        "provider": _clean(form.provider),
        "serial_no": _clean(form.serial_no),
        "return_by": form.return_by,
    }
    statement = insert(Warranty).values(
        user_id=user_id, line_item_id=line_id, kind=kind.value, **values
    )
    db.execute(
        statement.on_conflict_do_update(
            constraint="uq_warranties_line_item_id_kind", set_=values
        ).execution_options(synchronize_session=False)
    )
    db.flush()
    db.expire_all()
    return get_asset(db, user_id, line_id)


def set_status(
    db: Session,
    user_id: uuid.UUID,
    line_id: uuid.UUID,
    status: AssetStatus,
    on: dt.date | None = None,
) -> AssetRow:
    """Mark the item owned, sold or disposed (`on` the day it happened). The caller commits."""
    get_asset(db, user_id, line_id)
    if status == AssetStatus.OWNED:
        db.execute(delete(Asset).where(Asset.user_id == user_id, Asset.line_item_id == line_id))
    else:
        statement = insert(Asset).values(
            user_id=user_id, line_item_id=line_id, status=status.value, status_on=on
        )
        db.execute(
            statement.on_conflict_do_update(
                constraint="uq_assets_line_item_id",
                set_={"status": status.value, "status_on": on},
            )
        )
    db.flush()
    db.expire_all()
    return get_asset(db, user_id, line_id)


def counts(rows: Sequence[AssetRow], on: dt.date) -> dict[WarrantyStatus, int]:
    """How many owned items are in each warranty status."""
    out = dict.fromkeys(WarrantyStatus, 0)
    for row in rows:
        if row.status == AssetStatus.OWNED:
            covering = row.covering
            out[warranty_status(covering.ends_on if covering else None, on)] += 1
    return out

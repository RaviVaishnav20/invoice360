"""Purchase type of each line item, first pass (S-13.3, architecture §11).

A line item's `purchase_nature` is its category's `default_purchase_nature`, with one exception:
an item under Electronics or Appliances (the top-level category, any depth below it) is `durable`
only when its value in AED is at least `DURABLE_MIN_AED` (default 500). A cheaper one (a cable, a
charger) is `consumable`. When its AED value can't be worked out (no line total, or no rate for
the invoice currency yet) it keeps the category default. The only item of an invoice that prints
no price beside it is worth the invoice's grand total (`sole_line_total`, S-34.3).

A line item whose product the user buys regularly (`recurring_products`, S-19.2) is always
`consumable`.

Every line of a travel booking (S-22.1: an invoice of kind `flight_ticket` or `hotel_booking`, or
read under the `travel` category) is `travel`, whatever its category: the fare, the taxes and the
bags are all part of the trip. A line whose category the user chose (`user`, or their own
`override` for that description) keeps its category's nature instead.

An item without a category has no purchase nature. The value is worked out again whenever the
item's category, amount or the invoice's rate may have changed; running it twice sets the same
values. `refresh_invoice_natures` then works out the invoice's warranties again (S-20.1), since a
default warranty depends on the purchase nature.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.fx.rates import AED
from app.models import Category, CategorySource, Invoice, LineItem, PurchaseNature
from app.products.recurring import keep_recurring_consumable
from app.warranties.service import refresh_invoice_warranties

# Top-level categories (case ignored) whose items are durable only from the AED threshold up.
THRESHOLD_ROOTS = frozenset({"electronics", "appliances"})

# Invoices whose every line is travel (S-22.1), by document kind or extraction category.
TRAVEL_DOC_KINDS = frozenset({"flight_ticket", "hotel_booking"})
TRAVEL_CATEGORY = "travel"
# Category sources that are the user's own choice, never overridden by the travel rule.
USER_CHOSEN = frozenset({CategorySource.USER.value, CategorySource.OVERRIDE.value})


@dataclass(frozen=True)
class CategoryNature:
    default: PurchaseNature
    by_threshold: bool  # under a THRESHOLD_ROOTS top-level category


def load_natures(db: Session) -> dict[uuid.UUID, CategoryNature]:
    """Every category's default purchase nature, and whether the AED threshold applies to it."""
    rows = db.execute(
        select(Category.id, Category.parent_id, Category.name, Category.default_purchase_nature)
    ).all()
    parent = {row.id: row.parent_id for row in rows}
    name = {row.id: row.name for row in rows}

    def root(category_id: uuid.UUID) -> uuid.UUID:
        seen: set[uuid.UUID] = set()
        while (up := parent.get(category_id)) is not None and up not in seen:
            seen.add(category_id)
            category_id = up
        return category_id

    return {
        row.id: CategoryNature(
            PurchaseNature(row.default_purchase_nature),
            name[root(row.id)].casefold() in THRESHOLD_ROOTS,
        )
        for row in rows
    }


def line_value(line: LineItem, sole_total: Decimal | None = None) -> Decimal | None:
    """The item's amount in the invoice currency: its total, else quantity times unit price, else
    `sole_total` (see `sole_line_total`)."""
    if line.line_total is not None:
        return line.line_total
    if line.qty is not None and line.unit_price is not None:
        return line.qty * line.unit_price
    return sole_total


def sole_line_total(invoice: Invoice, line_count: int) -> Decimal | None:
    """The invoice's grand total when it has exactly one line item, else None. Some invoices print
    no price beside the item (a Flipkart order confirmation, S-34.3): the only item then costs what
    the invoice does. With several items the total is never split between them."""
    return invoice.grand_total if line_count == 1 else None


def aed_rate(invoice: Invoice) -> Decimal | None:
    """AED per unit of the invoice currency: 1 for AED, else the stored rate (or None)."""
    if invoice.currency == AED:
        return Decimal(1)
    return invoice.fx_rate


def is_travel_booking(invoice: Invoice) -> bool:
    """True for a flight ticket or hotel booking, or anything read under the travel category."""
    category = (invoice.extras or {}).get("category")
    return invoice.doc_kind in TRAVEL_DOC_KINDS or category == TRAVEL_CATEGORY


def purchase_nature(
    category: CategoryNature | None, value_aed: Decimal | None, threshold_aed: Decimal
) -> PurchaseNature | None:
    """The purchase nature of an item in `category` worth `value_aed` (None when unknown)."""
    if category is None:
        return None
    if category.by_threshold and value_aed is not None and value_aed < threshold_aed:
        return PurchaseNature.CONSUMABLE
    return category.default


def set_natures(db: Session, invoice: Invoice, lines: Sequence[LineItem]) -> None:
    """Set `purchase_nature` on `lines`, every line item of `invoice`. The caller flushes or
    commits."""
    if not lines:
        return
    natures = load_natures(db)
    threshold = get_settings().durable_min_aed
    rate = aed_rate(invoice)
    travel = is_travel_booking(invoice)
    sole_total = sole_line_total(invoice, len(lines))
    for line in lines:
        if travel and line.category_source not in USER_CHOSEN:
            line.purchase_nature = PurchaseNature.TRAVEL.value
            continue
        category = natures.get(line.category_id) if line.category_id else None
        value = line_value(line, sole_total)
        value_aed = value * rate if value is not None and rate is not None else None
        nature = purchase_nature(category, value_aed, threshold)
        line.purchase_nature = nature.value if nature else None
    keep_recurring_consumable(db, invoice.user_id, lines)


def refresh_invoice_natures(db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID) -> None:
    """Set `purchase_nature` on every line item of the invoice, then its warranties. The caller
    commits."""
    invoice = db.scalars(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.user_id == user_id)
    ).one_or_none()
    if invoice is None:
        return
    lines = db.scalars(
        select(LineItem).where(LineItem.invoice_id == invoice_id, LineItem.user_id == user_id)
    ).all()
    set_natures(db, invoice, lines)
    db.flush()
    refresh_invoice_warranties(db, user_id, invoice_id)

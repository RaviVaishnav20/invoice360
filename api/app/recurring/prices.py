"""A product's price per litre, kg or piece over time, and which store sells it cheaper (S-21.2,
architecture §11).

**What was paid** for a line is its share of the invoice's AED amount, as on the Overview and the
Recurring tab (`app.recurring.service`): the invoice's AED amount split over its positive lines in
proportion to `line_total`, so tax, shipping and discounts are shared out.

**How much was bought**, in the product's base unit (`L`, `kg` or `pcs`):

- `qty x pack_size` when the description gives a pack size ("Almarai 2L" x 2 = 4 L), S-19.1;
- otherwise `qty` in the line's own unit when that is a weight, a volume or a count (bananas,
  1.2 kg);
- otherwise `qty` pieces.

Lines measured in another unit than the product's are left out, so a price per litre is never
mixed with a price per kg. The product's unit is the one it was matched with, or else the unit most
of its lines have.

- **Price points:** one per invoice, over the 12 months ending with this one: the AED paid for all
  the product's lines on it divided by the quantity they add up to.
- **Stores:** over the last 90 days (today included), per merchant, the AED paid divided by the
  quantity bought there, so a big pack weighs more than a small one. Cheapest first.

Display amounts are worked out per spend day with the display converter, as on the Overview. For an
admin's "view as" the same queries read the `admin_spending_*` views.
"""

import datetime as dt
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.admin.views import USER_TABLES, Source
from app.models import ProductUnit
from app.overview import service as overview
from app.overview.service import Aggregator, Money, add_months, month_start
from app.products.normalise import base_unit

TREND_MONTHS = 12
STORE_DAYS = 90
FILS = Decimal("0.01")
UNIT_ORDER = [u.value for u in ProductUnit]


class ProductNotFound(LookupError):
    """No such product, or the user has never bought it."""


@dataclass
class PricePoint:
    day: dt.date
    invoice_id: uuid.UUID
    merchant_id: uuid.UUID | None
    merchant: str | None
    quantity: Decimal  # in the product's unit
    paid: Money
    unit_price: Money


@dataclass
class _Store:
    merchant_id: uuid.UUID | None
    merchant: str | None
    quantity: Decimal = Decimal(0)
    paid: Money = field(default_factory=Money)
    purchases: int = 0


@dataclass
class StorePrice:
    merchant_id: uuid.UUID | None
    merchant: str | None
    unit_price: Money
    purchases: int  # invoices in the window
    vs_cheapest_pct: Decimal  # 0 for the cheapest; 12.5 means 12.5% dearer


@dataclass
class ProductPrices:
    product_id: uuid.UUID
    name: str
    unit: str
    display_currency: str
    points: list[PricePoint]
    stores: list[StorePrice]
    stores_since: dt.date


@dataclass
class _Line:
    invoice_id: uuid.UUID
    day: dt.date
    merchant_id: uuid.UUID | None
    unit: str
    quantity: Decimal
    aed: Decimal


def quantity(
    qty: Decimal | None,
    unit: str | None,
    pack_size: Decimal | None,
    pack_unit: str | None,
) -> tuple[Decimal, str] | None:
    """How much a line bought, in a base unit (see the module notes). None when nothing was."""
    count = qty if qty is not None else Decimal(1)
    if count <= 0:
        return None
    if pack_size is not None and pack_unit:
        return count * pack_size, pack_unit
    measured = base_unit(unit)
    if measured is not None:
        base, factor = measured
        return count * factor, base.value
    return count, ProductUnit.PIECE.value


def _fils(value: Decimal) -> Decimal:
    return value.quantize(FILS, rounding=ROUND_HALF_UP)


def _per_unit(paid: Money, amount: Decimal) -> Money:
    display = None if paid.display is None else _fils(paid.display / amount)
    return Money(_fils(paid.aed / amount), display)


def product_prices(
    db: Session,
    user_id: uuid.UUID,
    product_id: uuid.UUID,
    display_currency: str,
    source: Source = USER_TABLES,
) -> ProductPrices:
    now = overview.today()
    trend_start = add_months(month_start(now), -(TREND_MONTHS - 1))
    stores_since = now - dt.timedelta(days=STORE_DAYS - 1)

    p = source.products.c
    product = db.execute(select(p.name, p.unit).where(p.id == product_id)).one_or_none()
    li = source.line_items.c
    bought = db.scalar(
        select(func.count()).where(li.user_id == user_id, li.product_id == product_id)
    )
    if product is None or not bought:
        raise ProductNotFound(product_id)

    agg = Aggregator(db, user_id, display_currency, (), source)
    base = agg.base
    lines = (
        select(
            li.invoice_id,
            li.product_id,
            li.qty,
            li.unit,
            li.pack_size,
            li.pack_unit,
            li.line_total,
            func.sum(li.line_total).over(partition_by=li.invoice_id).label("lines_total"),
        )
        .where(li.user_id == user_id, li.line_total > 0)
        .cte("lines")
    )
    share = base.c.aed * lines.c.line_total / lines.c.lines_total
    rows = db.execute(
        select(
            lines.c.invoice_id,
            base.c.day,
            base.c.merchant_id,
            lines.c.qty,
            lines.c.unit,
            lines.c.pack_size,
            lines.c.pack_unit,
            share.label("aed"),
        )
        .select_from(base.join(lines, lines.c.invoice_id == base.c.id))
        .where(
            lines.c.product_id == product_id,
            and_(base.c.day >= min(trend_start, stores_since), base.c.day <= now),
        )
    ).all()

    measured: list[_Line] = []
    for row in rows:
        found = quantity(row.qty, row.unit, row.pack_size, row.pack_unit)
        if found is not None:
            amount, unit = found
            measured.append(_Line(row.invoice_id, row.day, row.merchant_id, unit, amount, row.aed))

    unit = product.unit or _most_common_unit(measured)
    measured = [line for line in measured if line.unit == unit]
    names = _merchant_names(db, source, {line.merchant_id for line in measured})

    # One point per invoice.
    per_invoice: dict[uuid.UUID, list[_Line]] = defaultdict(list)
    for line in measured:
        per_invoice[line.invoice_id].append(line)
    points: list[PricePoint] = []
    for invoice_id, group in per_invoice.items():
        first = group[0]
        amount = sum((line.quantity for line in group), Decimal(0))
        paid = Money()
        for line in group:
            paid.add(line.aed, agg.display.total(None, None, line.aed, line.day))
        points.append(
            PricePoint(
                day=first.day,
                invoice_id=invoice_id,
                merchant_id=first.merchant_id,
                merchant=names.get(first.merchant_id),
                quantity=amount,
                paid=paid.rounded(),
                unit_price=_per_unit(paid, amount),
            )
        )
    points.sort(key=lambda pt: (pt.day, pt.merchant or "", pt.invoice_id))

    # Stores over the last 90 days, weighted by how much was bought.
    stores: dict[uuid.UUID | None, _Store] = {}
    for pt in points:
        if pt.day < stores_since:
            continue
        store = stores.setdefault(pt.merchant_id, _Store(pt.merchant_id, pt.merchant))
        store.quantity += pt.quantity
        store.paid.add(pt.paid.aed, pt.paid.display)
        store.purchases += 1
    ranked = sorted(
        (
            (_per_unit(s.paid, s.quantity), s)
            for s in stores.values()
            if s.quantity > 0 and s.paid.aed > 0
        ),
        key=lambda pair: (pair[0].aed, pair[1].merchant or "~", str(pair[1].merchant_id)),
    )
    cheapest = ranked[0][0].aed if ranked else Decimal(0)
    store_prices = [
        StorePrice(
            merchant_id=s.merchant_id,
            merchant=s.merchant,
            unit_price=price,
            purchases=s.purchases,
            vs_cheapest_pct=(
                ((price.aed - cheapest) / cheapest * 100).quantize(
                    Decimal("0.1"), rounding=ROUND_HALF_UP
                )
                if cheapest
                else Decimal(0)
            ),
        )
        for price, s in ranked
    ]

    return ProductPrices(
        product_id=product_id,
        name=product.name,
        unit=unit,
        display_currency=agg.display.currency,
        points=[pt for pt in points if pt.day >= trend_start],
        stores=store_prices,
        stores_since=stores_since,
    )


def _most_common_unit(lines: list[_Line]) -> str:
    if not lines:
        return ProductUnit.PIECE.value
    counts = Counter(line.unit for line in lines)
    return min(counts, key=lambda u: (-counts[u], UNIT_ORDER.index(u)))


def _merchant_names(
    db: Session, source: Source, ids: set[uuid.UUID | None]
) -> dict[uuid.UUID | None, str]:
    wanted = [i for i in ids if i is not None]
    if not wanted:
        return {}
    m = source.merchants.c
    return dict(db.execute(select(m.id, m.name).where(m.id.in_(wanted))).all())

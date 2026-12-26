"""What the things bought often cost: the Recurring tab (S-21.1, S-34.16, architecture §11, §12).

Everything is about the products the user buys often (`recurring_products`, worked out by
`app.products.recurring`: bought on 3 or more days in the last 6 calendar months) and their line
items in that same window, this month included.

Spend is counted as on the Overview (`app.overview.service`): invoices that count in totals and
have an AED amount, on their spend day, with each invoice's AED amount split over its lines in
proportion to their positive `line_total`, so tax, shipping and discounts are shared out.

- **Headline numbers:** spent on these items this month; their average per complete month of the
  window, counted from the month they were first bought in it (no average without a complete
  month); and their share of all spending in the window (the Overview's total for those days).
- **By category:** spend and items bought per category and sub-category, per month. A line counts
  under its own category: under its top-level category, and under the child of that category it
  sits in (or the top-level category itself, for a line placed directly on it). Lines without a
  category are "uncategorised". Items bought: the line's quantity, or one for a line without one
  or weighed in kg or L.
- **Products:** each with the days it was bought, the quantity, total spent, average price and the
  day it was last bought, in the window. Quantity is in kg or L when every line of the product
  was weighed or measured that way, else in packs or pieces (`price_unit` None); the average price
  is per that unit. A product with a steady rhythm (`is_regular`) also has its average gap and the
  day it's next due. Each product sits in the category it was bought under most. Most spent first.

Display amounts are worked out per spend day with the display converter, then summed, as on the
Overview. For an admin's "view as" the same queries read the `admin_spending_*` views.
"""

import datetime as dt
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.admin.views import USER_TABLES, Source
from app.config import get_settings
from app.overview import service as overview
from app.overview.service import (
    Aggregator,
    CategoryNode,
    Money,
    add_months,
    bucket_under,
    month_start,
)
from app.products.normalise import base_unit
from app.products.recurring import WINDOW_MONTHS, is_regular, window_start

PERCENT = Decimal("0.1")
QUANTITY = Decimal("0.001")
MEASURED = frozenset({"kg", "L"})  # units a quantity can be summed in


@dataclass
class Headline:
    this_month: Money
    average_month: Money | None  # None: no complete month yet
    share: Decimal | None  # percent of all spending in the window; None when nothing was spent


@dataclass
class CategorySpend:
    id: uuid.UUID | None  # None: uncategorised
    parent_id: uuid.UUID | None  # None: a top-level row
    name: str | None
    total: Money
    items: Decimal
    months: list[Money]  # one per month of the window, oldest first


@dataclass
class BoughtOften:
    product_id: uuid.UUID
    name: str
    category_id: uuid.UUID | None  # the category it was bought under most
    top_category_id: uuid.UUID | None
    purchases: int  # days it was bought in the window
    quantity: Decimal
    price_unit: str | None  # kg or L; None: packs or pieces
    spent: Money
    average_price: Money | None  # None: no quantity
    last_bought_on: dt.date
    avg_gap_days: Decimal | None  # None: no steady rhythm
    next_due_on: dt.date | None


@dataclass
class RecurringSpend:
    display_currency: str
    months: list[dt.date]  # the window's months, oldest first; the last is this month
    headline: Headline
    categories: list[CategorySpend]
    products: list[BoughtOften]


@dataclass
class _Product:
    days: set[dt.date] = field(default_factory=set)
    spent: Money = field(default_factory=Money)
    by_category: dict[uuid.UUID | None, Decimal] = field(
        default_factory=lambda: defaultdict(Decimal)
    )
    # base unit → quantity
    measured: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    counted: Decimal = Decimal(0)  # packs or pieces
    weighed_lines: int = 0
    any_unmeasured: bool = False


def _quantity(qty: Decimal | None, unit: str | None) -> tuple[str | None, Decimal]:
    """A line's quantity: (kg or L, amount in it) when weighed or measured, else (None, count)."""
    amount = Decimal(qty) if qty is not None and qty > 0 else Decimal(1)
    found = base_unit(unit)
    if found is not None and found[0].value in MEASURED:
        return found[0].value, amount * found[1]
    return None, amount


def _per(money: Money, by: Decimal) -> Money:
    display = None if money.display is None else money.display / by
    return Money(money.aed / by, display).rounded()


def recurring_spend(
    db: Session,
    user_id: uuid.UUID,
    display_currency: str,
    source: Source = USER_TABLES,
) -> RecurringSpend:
    now = overview.today()
    start = window_start(now)
    months = [add_months(start, n) for n in range(WINDOW_MONTHS)]
    index = {m: n for n, m in enumerate(months)}

    agg = Aggregator(db, user_id, display_currency, (), source)
    base = agg.base
    li = source.line_items.c
    r = source.recurring_products.c
    lines = (
        select(
            li.invoice_id,
            li.product_id,
            li.category_id,
            li.qty,
            li.unit,
            li.line_total,
            func.sum(li.line_total).over(partition_by=li.invoice_id).label("lines_total"),
        )
        .where(li.user_id == user_id, li.line_total > 0)
        .cte("lines")
    )
    often = select(r.product_id).where(r.user_id == user_id)
    share = base.c.aed * lines.c.line_total / lines.c.lines_total
    rows = db.execute(
        select(
            lines.c.product_id,
            lines.c.category_id,
            lines.c.qty,
            lines.c.unit,
            base.c.day,
            share.label("aed"),
        )
        .select_from(base.join(lines, lines.c.invoice_id == base.c.id))
        .where(
            and_(base.c.day >= start, base.c.day <= now),
            lines.c.product_id.in_(often),
        )
    ).all()

    c = source.categories.c
    nodes = {
        row.id: CategoryNode(row.id, row.parent_id, row.name)
        for row in db.execute(select(c.id, c.parent_id, c.name))
    }

    def top_of(leaf: uuid.UUID | None) -> uuid.UUID | None:
        found = bucket_under(nodes, leaf, None)
        return found if isinstance(found, uuid.UUID) else None

    def under(leaf: uuid.UUID | None, top: uuid.UUID) -> uuid.UUID:
        found = bucket_under(nodes, leaf, top)
        return found if isinstance(found, uuid.UUID) else top

    per_month = [Money() for _ in months]
    # (category, parent) → per-month money and items; parent None for top-level rows.
    cat_money: dict[tuple[uuid.UUID | None, uuid.UUID | None], list[Money]] = {}
    cat_items: dict[tuple[uuid.UUID | None, uuid.UUID | None], Decimal] = defaultdict(Decimal)
    products: dict[uuid.UUID, _Product] = defaultdict(_Product)
    for row in rows:
        aed = Decimal(row.aed)
        display = agg.display.total(None, None, aed, row.day)
        n = index[month_start(row.day)]
        per_month[n].add(aed, display)
        measured_in, amount = _quantity(row.qty, row.unit)
        items = Decimal(1) if measured_in else amount

        leaf = row.category_id if row.category_id in nodes else None
        top = top_of(leaf)
        keys: list[tuple[uuid.UUID | None, uuid.UUID | None]] = [(top, None)]
        if top is not None:
            keys.append((under(leaf, top), top))
        for key in keys:
            cat_money.setdefault(key, [Money() for _ in months])[n].add(aed, display)
            cat_items[key] += items

        p = products[row.product_id]
        p.days.add(row.day)
        p.spent.add(aed, display)
        p.by_category[leaf] += aed
        if measured_in:
            p.measured[measured_in] += amount
            p.weighed_lines += 1
        else:
            p.any_unmeasured = True
            p.counted += amount

    return RecurringSpend(
        display_currency=agg.display.currency,
        months=months,
        headline=_headline(agg, start, now, per_month),
        categories=_categories(nodes, cat_money, cat_items),
        products=_products(db, user_id, source, products, top_of),
    )


def _headline(
    agg: Aggregator,
    start: dt.date,
    now: dt.date,
    per_month: list[Money],
) -> Headline:
    """`per_month` runs over the window; its last month is this one, still going."""
    first = next((n for n, m in enumerate(per_month) if m.aed > 0), None)
    complete = [] if first is None else list(range(first, len(per_month) - 1))
    average = None
    if complete:
        total = Money()
        for n in complete:
            total.add(per_month[n].aed, per_month[n].display)
        average = _per(total, Decimal(len(complete)))

    in_window = Money()
    for m in per_month:
        in_window.add(m.aed, m.display)
    everything, _ = agg.total(agg.daily(start, now), start, now)
    share = None
    if everything.aed > 0:
        share = (in_window.aed * 100 / everything.aed).quantize(PERCENT, rounding=ROUND_HALF_UP)
    return Headline(this_month=per_month[-1].rounded(), average_month=average, share=share)


def _categories(
    nodes: dict[uuid.UUID, CategoryNode],
    money: dict[tuple[uuid.UUID | None, uuid.UUID | None], list[Money]],
    items: dict[tuple[uuid.UUID | None, uuid.UUID | None], Decimal],
) -> list[CategorySpend]:
    out = []
    for (category_id, parent_id), months in money.items():
        total = Money()
        for m in months:
            total.add(m.aed, m.display)
        node = nodes.get(category_id) if category_id is not None else None
        out.append(
            CategorySpend(
                id=category_id,
                parent_id=parent_id,
                name=node.name if node else None,
                total=total.rounded(),
                items=items[(category_id, parent_id)].quantize(QUANTITY).normalize(),
                months=[m.rounded() for m in months],
            )
        )
    # Top-level rows first, each by spend; then sub-category rows, by spend.
    out.sort(key=lambda c: (c.parent_id is not None, -c.total.aed, c.name or "", str(c.id)))
    return out


def _products(
    db: Session,
    user_id: uuid.UUID,
    source: Source,
    bought: dict[uuid.UUID, _Product],
    top_of: Callable[[uuid.UUID | None], uuid.UUID | None],
) -> list[BoughtOften]:
    if not bought:
        return []
    max_cv = get_settings().recurring_max_cv
    r = source.recurring_products.c
    p = source.products.c
    rows = db.execute(
        select(r.product_id, p.name, r.avg_gap_days, r.gap_cv)
        .join(source.products, p.id == r.product_id)
        .where(r.user_id == user_id, r.product_id.in_(bought.keys()))
    ).all()
    items = []
    for row in rows:
        b = bought[row.product_id]
        if b.measured and not b.any_unmeasured and len(b.measured) == 1:
            ((price_unit, quantity),) = b.measured.items()
        else:  # packs or pieces; in a mix, a weighed line counts as one
            price_unit, quantity = None, b.counted + b.weighed_lines
        category_id = max(b.by_category, key=lambda k: (b.by_category[k], str(k)))
        last = max(b.days)
        gap = Decimal(row.avg_gap_days)
        regular = is_regular(Decimal(row.gap_cv), max_cv)
        items.append(
            BoughtOften(
                product_id=row.product_id,
                name=row.name,
                category_id=category_id,
                top_category_id=top_of(category_id),
                purchases=len(b.days),
                quantity=quantity.quantize(QUANTITY).normalize(),
                price_unit=price_unit,
                spent=b.spent.rounded(),
                average_price=_per(b.spent, quantity) if quantity > 0 else None,
                last_bought_on=last,
                avg_gap_days=gap if regular else None,
                next_due_on=last + dt.timedelta(days=round(gap)) if regular else None,
            )
        )
    items.sort(key=lambda i: (-i.spent.aed, i.name, i.product_id))
    return items

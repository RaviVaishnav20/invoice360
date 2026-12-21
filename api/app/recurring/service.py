"""What everyday purchases cost each month: the Recurring tab (S-21.1, architecture §11, §12).

Spend is counted as on the Overview (`app.overview.service`): invoices that count in totals and
have an AED amount, on their spend day, with each invoice's AED amount split over its lines in
proportion to their positive `line_total`, so tax, shipping and discounts are shared out.

- **Monthly consumables spend:** the AED share of line items whose purchase type is `consumable`,
  per calendar month, for the 12 months ending with this one (this month is marked partial).
- **Next month's estimate:** the average of the last 3 complete months. When the user's
  consumables history starts inside those months, only the months from its first one count, so a
  new user isn't averaged with empty months. No estimate without a complete month.
- **Recurring products:** the user's `recurring_products` (S-19.2), with how often each is bought
  and its monthly cost: the AED share of its lines over the same complete months, divided by the
  number of those months on or after the month it was first bought. Sorted by monthly cost.

Display amounts are worked out per spend day with the display converter, then summed, as on the
Overview. For an admin's "view as" the same queries read the `admin_spending_*` views.
"""

import datetime as dt
import uuid
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.admin.views import USER_TABLES, Source
from app.models import PurchaseNature
from app.overview import service as overview
from app.overview.service import Aggregator, Money, add_months, month_start

CHART_MONTHS = 12
ESTIMATE_MONTHS = 3
TOP_PRODUCTS = 10


@dataclass
class Month:
    month: dt.date  # the first of the month
    money: Money
    partial: bool  # this month, still going


@dataclass
class Estimate:
    month: dt.date  # the month estimated: next month
    money: Money
    based_on: list[dt.date]  # the complete months averaged


@dataclass
class RecurringItem:
    product_id: uuid.UUID
    name: str
    unit: str | None
    purchases: int  # days it was bought
    avg_gap_days: Decimal
    last_bought_on: dt.date
    monthly: Money | None  # None: first bought this month, no complete month yet


@dataclass
class RecurringSpend:
    display_currency: str
    months: list[Month]
    estimate: Estimate | None
    products: list[RecurringItem]


def _average(total: Money, months: int) -> Money:
    display = None if total.display is None else total.display / months
    return Money(total.aed / months, display).rounded()


def recurring_spend(
    db: Session,
    user_id: uuid.UUID,
    display_currency: str,
    source: Source = USER_TABLES,
) -> RecurringSpend:
    now = overview.today()
    this_month = month_start(now)
    chart_start = add_months(this_month, -(CHART_MONTHS - 1))
    complete = [add_months(this_month, -n) for n in range(ESTIMATE_MONTHS, 0, -1)]

    agg = Aggregator(db, user_id, display_currency, (), source)
    base = agg.base
    li = source.line_items.c
    lines = (
        select(
            li.invoice_id,
            li.product_id,
            (li.purchase_nature == PurchaseNature.CONSUMABLE.value).label("consumable"),
            li.line_total,
            func.sum(li.line_total).over(partition_by=li.invoice_id).label("lines_total"),
        )
        .where(li.user_id == user_id, li.line_total > 0)
        .cte("lines")
    )
    share = base.c.aed * lines.c.line_total / lines.c.lines_total
    rows = db.execute(
        select(lines.c.product_id, lines.c.consumable, base.c.day, func.sum(share))
        .select_from(base.join(lines, lines.c.invoice_id == base.c.id))
        .where(and_(base.c.day >= chart_start, base.c.day <= now))
        .group_by(lines.c.product_id, lines.c.consumable, base.c.day)
    ).all()

    consumables: dict[dt.date, Money] = defaultdict(Money)
    by_product: dict[uuid.UUID, dict[dt.date, Money]] = defaultdict(lambda: defaultdict(Money))
    for product_id, consumable, day, aed in rows:
        display = agg.display.total(None, None, aed, day)
        month = month_start(day)
        if consumable:
            consumables[month].add(aed, display)
        if product_id is not None:
            by_product[product_id][month].add(aed, display)

    months = [
        Month(m, consumables[m].rounded() if m in consumables else Money(), m == this_month)
        for m in (add_months(chart_start, n) for n in range(CHART_MONTHS))
    ]

    estimate = None
    first = _first_consumable_month(agg, now)
    based_on = [m for m in complete if first is not None and m >= first]
    if based_on:
        total = Money()
        for m in based_on:
            total.add(consumables[m].aed, consumables[m].display)
        estimate = Estimate(add_months(this_month, 1), _average(total, len(based_on)), based_on)

    return RecurringSpend(
        display_currency=agg.display.currency,
        months=months,
        estimate=estimate,
        products=_products(db, user_id, source, complete, by_product),
    )


def _first_consumable_month(agg: Aggregator, until: dt.date) -> dt.date | None:
    """The month of the user's first consumable purchase up to `until`. Looked up over all time,
    so a history longer than the chart still has every complete month averaged."""
    li = agg.source.line_items.c
    first = agg.db.scalar(
        select(func.min(agg.base.c.day))
        .select_from(agg.base.join(agg.source.line_items, li.invoice_id == agg.base.c.id))
        .where(
            li.user_id == agg.user_id,
            li.line_total > 0,
            li.purchase_nature == PurchaseNature.CONSUMABLE.value,
            agg.base.c.day <= until,
        )
    )
    return month_start(first) if first is not None else None


def _products(
    db: Session,
    user_id: uuid.UUID,
    source: Source,
    complete: list[dt.date],
    spend: dict[uuid.UUID, dict[dt.date, Money]],
) -> list[RecurringItem]:
    r = source.recurring_products.c
    p = source.products.c
    rows = db.execute(
        select(
            r.product_id,
            p.name,
            p.unit,
            r.purchases,
            r.avg_gap_days,
            r.first_bought_on,
            r.last_bought_on,
        )
        .join(source.products, p.id == r.product_id)
        .where(r.user_id == user_id)
    ).all()
    items = []
    for row in rows:
        counted = [m for m in complete if m >= month_start(row.first_bought_on)]
        monthly = None
        if counted:
            total = Money()
            for m in counted:
                money = spend.get(row.product_id, {}).get(m, Money())
                total.add(money.aed, money.display)
            monthly = _average(total, len(counted))
        items.append(
            RecurringItem(
                product_id=row.product_id,
                name=row.name,
                unit=row.unit,
                purchases=row.purchases,
                avg_gap_days=Decimal(row.avg_gap_days),
                last_bought_on=row.last_bought_on,
                monthly=monthly,
            )
        )
    items.sort(key=lambda i: (-(i.monthly.aed if i.monthly else Decimal(-1)), i.name, i.product_id))
    return items[:TOP_PRODUCTS]

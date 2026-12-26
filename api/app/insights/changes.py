"""What changed: the Insights report (S-34.17, architecture §11-12).

The chosen range (by default the last 12 calendar months) is compared with the period of the same
number of days just before it. Spend is counted exactly as the Overview counts it
(`app.overview.service.Aggregator`, no filters, every country), so a category's amount here is its
amount on the Overview for the same range:

- **Headline**: total spend and purchases (invoices and statement rows, refunds included), the
  average purchase (spend over purchases), and dining's share of spend (dining as
  `app.insights.service.dining` counts it), each now and before.
- **Categories**: spend per top-level category (the Overview's Categories panel, with Cash
  (unaccounted)) now and before, and the change. Categories with nothing in either period don't
  show. Most change (up or down) first.
- **Heatmap**: spend and purchases in the range per ISO weekday and part of the month
  (`app.overview.behind.slot`): days 1-7, 8-14, 15-21, 22 to the end.

Changes in percent are None when the earlier amount is zero (nothing to compare with).
"""

import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.admin.views import USER_TABLES, Source
from app.insights import service
from app.overview.behind import MONTH_PARTS, WEEKDAYS, slot
from app.overview.filters import CASH_CATEGORY
from app.overview.service import ZERO, Aggregator, Bucket, CategoryNode, Money

PERCENT = Decimal("0.1")
HUNDRED = Decimal(100)


def previous_period(start: dt.date, end: dt.date) -> tuple[dt.date, dt.date]:
    """The period of the same number of days that ends the day before `start`."""
    days = (end - start).days + 1
    before_end = start - dt.timedelta(days=1)
    return before_end - dt.timedelta(days=days - 1), before_end


def percent_change(now: Decimal, before: Decimal) -> Decimal | None:
    """`now` against `before`, in percent to one decimal; None when `before` is zero."""
    if before == 0:
        return None
    return ((now - before) / abs(before) * HUNDRED).quantize(PERCENT, rounding=ROUND_HALF_UP)


def difference(now: Money, before: Money) -> Money:
    display = None
    if now.display is not None and before.display is not None:
        display = now.display - before.display
    return Money(now.aed - before.aed, display)


def share(part: Decimal, whole: Decimal) -> Decimal | None:
    """`part` as a percent of `whole`, to one decimal; None when `whole` isn't positive."""
    if whole <= 0:
        return None
    return (part / whole * HUNDRED).quantize(PERCENT, rounding=ROUND_HALF_UP)


@dataclass
class Headline:
    spend: Money
    purchases: int
    average: Money | None  # spend per purchase; None with no purchases
    dining: Money
    dining_share: Decimal | None  # dining's percent of spend


@dataclass
class HeadlineChange:
    """The headline now against before: percents (None with nothing before), and dining's share
    in percentage points (None when either period has no spend)."""

    spend: Decimal | None
    purchases: Decimal | None
    average: Decimal | None
    dining_share: Decimal | None


def headline_change(now: Headline, before: Headline) -> HeadlineChange:
    average = None
    if now.average is not None and before.average is not None:
        average = percent_change(now.average.aed, before.average.aed)
    points = None
    if now.dining_share is not None and before.dining_share is not None:
        points = now.dining_share - before.dining_share
    return HeadlineChange(
        spend=percent_change(now.spend.aed, before.spend.aed),
        purchases=percent_change(Decimal(now.purchases), Decimal(before.purchases)),
        average=average,
        dining_share=points,
    )


@dataclass
class CategoryChange:
    key: uuid.UUID | str | None  # a category id, None (uncategorised) or CASH_CATEGORY
    name: str | None  # None: uncategorised
    now: Money
    before: Money

    @property
    def change(self) -> Money:
        return difference(self.now, self.before)

    @property
    def percent(self) -> Decimal | None:
        return percent_change(self.now.aed, self.before.aed)


@dataclass
class Cell:
    weekday: int  # ISO: Monday is 1
    part: int  # of the month: 1 for days 1-7, 2 for 8-14, 3 for 15-21, 4 for 22 to the end
    spend: Money
    purchases: int


@dataclass
class Changes:
    date_from: dt.date
    date_to: dt.date
    before_from: dt.date
    before_to: dt.date
    display_currency: str
    now: Headline
    before: Headline
    categories: list[CategoryChange]
    cells: list[Cell]  # every weekday and part, Monday's first


def _headline(
    agg: Aggregator, days: dict[dt.date, Bucket], start: dt.date, end: dt.date, dining: Money
) -> Headline:
    spend, purchases = agg.total(days, start, end)
    average = None
    if purchases:
        display = None if spend.display is None else spend.display / purchases
        average = Money(spend.aed / purchases, display).rounded()
    return Headline(spend, purchases, average, dining, share(dining.aed, spend.aed))


def _category_key(node: CategoryNode | None, is_cash: bool) -> uuid.UUID | str | None:
    if is_cash:
        return CASH_CATEGORY
    return node.id if node else None


Named = dict[Any, tuple[str | None, Money]]


def _by_category(agg: Aggregator, start: dt.date, end: dt.date) -> Named:
    _, items = agg.by_category(start, end, None)
    out: Named = {}
    for node, _drill, money, is_cash in items:
        out[_category_key(node, is_cash)] = (node.name if node else None, money)
    return out


def _cells(days: dict[dt.date, Bucket], start: dt.date, end: dt.date) -> list[Cell]:
    sums: dict[tuple[int, int], Cell] = {
        (w, p): Cell(w, p, Money(), 0) for w in WEEKDAYS for p in MONTH_PARTS
    }
    for day, bucket in days.items():
        if start <= day <= end:
            cell = sums[slot(day)]
            cell.spend.add(bucket.money.aed, bucket.money.display)
            cell.purchases += bucket.count
    for cell in sums.values():
        cell.spend = cell.spend.rounded()
    return list(sums.values())


def changes(
    db: Session,
    user_id: uuid.UUID,
    display_currency: str,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    source: Source = USER_TABLES,
    countries: Sequence[str] = (),
) -> Changes:
    start, end = service.date_range(date_from, date_to)
    before_from, before_to = previous_period(start, end)
    agg = Aggregator(db, user_id, display_currency, countries, source, window=(before_from, end))
    days = agg.daily(before_from, end)

    dining_now = service.dining(db, user_id, display_currency, start, end, source).tally.spend
    dining_before = service.dining(
        db, user_id, display_currency, before_from, before_to, source
    ).tally.spend

    now_categories = _by_category(agg, start, end)
    before_categories = _by_category(agg, before_from, before_to)
    categories = []
    for key in now_categories.keys() | before_categories.keys():
        name_now, money_now = now_categories.get(key, (None, Money()))
        name_before, money_before = before_categories.get(key, (None, Money()))
        if money_now.aed == ZERO and money_before.aed == ZERO:
            continue
        categories.append(CategoryChange(key, name_now or name_before, money_now, money_before))
    categories.sort(key=lambda c: (-abs(c.change.aed), str(c.key)))

    return Changes(
        date_from=start,
        date_to=end,
        before_from=before_from,
        before_to=before_to,
        display_currency=agg.display.currency,
        now=_headline(agg, days, start, end, dining_now.rounded()),
        before=_headline(agg, days, before_from, before_to, dining_before.rounded()),
        categories=categories,
        cells=_cells(days, start, end),
    )

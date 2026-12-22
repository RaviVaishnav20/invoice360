"""Spending totals for the Overview tab (S-14.2, architecture §12).

Until the spend ledger takes over (M6), spend is read from invoices:

- An invoice counts when its document is `processed` or `needs_review`, it counts in totals (not an
  order screenshot replaced by its invoice, S-18.1) and it has an AED amount (`grand_total_aed`).
  One with a total but no AED amount yet (no rate) is left out and counted in `not_converted`.
- Its **spend day** is its own date, or the UTC day its document was uploaded: the same day its AED
  amount was converted at (`app.fx.convert.conversion_date`). Every date filter and bucket uses it.
- **By category**, an invoice's AED amount is split over its lines in proportion to their
  `line_total` (lines with a positive total only), so tax, shipping and discounts are shared out and
  category totals add up to total spend. A line without a category, and an invoice without such
  lines, count as uncategorised. Amounts are rounded to fils only after summing.
- Display amounts (S-12.3) are worked out per spend day with `DisplayConverter`, the same rate an
  invoice on that day is shown with, then summed. They are None when a day has no display rate.

- **Cash (unaccounted)** (S-27.4, `app.statements.cash`): cash withdrawn and not yet matched by a
  cash receipt counts as spend on top of the invoices, in every total, the trend, the categories
  (a top-level "Cash (unaccounted)" line) and the countries (the withdrawing account's country). It
  is the Overview's only spend read from statements until the spend ledger (S-29.1); Insights,
  Recurring and Trips don't count it yet, and neither does an admin's "view as", which can't read
  transactions.

Every query filters on `user_id` as well as running in the user's session (row-level security).
For an admin's "view as" (S-15.2) the same queries read the `admin_spending_*` views instead
(`source=ADMIN_VIEWS`), in a transaction run as `app_admin`.
"""

import datetime as dt
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import CTE, Date, and_, case, cast, func, literal, select
from sqlalchemy.orm import Session

from app.admin import views
from app.admin.views import USER_TABLES, Source
from app.fx.convert import FILS, DisplayConverter
from app.insights.dining import RESTAURANT
from app.insights.gst import GST_PARTS
from app.models import Document, DocumentStatus, Invoice
from app.statements import cash

INCLUDED = (DocumentStatus.PROCESSED.value, DocumentStatus.NEEDS_REVIEW.value)
TREND_MONTHS = 12
TOP_MERCHANTS = 10
RECENT = 10
ZERO = Decimal(0)


def today() -> dt.date:
    """Today in UTC, like the upload day of an undated invoice. Tests replace it."""
    return dt.datetime.now(dt.UTC).date()


def month_start(day: dt.date) -> dt.date:
    return day.replace(day=1)


def add_months(day: dt.date, months: int) -> dt.date:
    """The first of the month `months` after `day`'s month (negative goes back)."""
    index = day.year * 12 + day.month - 1 + months
    return dt.date(index // 12, index % 12 + 1, 1)


def default_range(on: dt.date) -> tuple[dt.date, dt.date]:
    """The last 12 calendar months, this one included."""
    return add_months(on, -(TREND_MONTHS - 1)), on


@dataclass
class Money:
    """An amount in AED and in the display currency (None when a rate is missing)."""

    aed: Decimal = ZERO
    display: Decimal | None = ZERO

    def add(self, aed: Decimal, display: Decimal | None) -> None:
        self.aed += aed
        self.display = None if self.display is None or display is None else self.display + display

    def rounded(self) -> "Money":
        display = None if self.display is None else _fils(self.display)
        return Money(_fils(self.aed), display)


def _fils(amount: Decimal) -> Decimal:
    return amount.quantize(FILS, rounding=ROUND_HALF_UP)


@dataclass
class Bucket:
    key: Any  # what the rows were grouped by: a day, an ID, a country
    money: Money = field(default_factory=Money)
    count: int = 0


@dataclass(frozen=True)
class CategoryNode:
    id: uuid.UUID
    parent_id: uuid.UUID | None
    name: str


@dataclass
class Overview:
    date_from: dt.date
    date_to: dt.date
    display_currency: str
    this_month: Money
    year_to_date: Money
    in_range: Money
    invoice_count: int
    trend: list[tuple[dt.date, Money]]
    category_parent: CategoryNode | None
    # node (None: uncategorised, or unaccounted cash), can be drilled into, amount, unaccounted cash
    categories: list[tuple[CategoryNode | None, bool, Money, bool]]
    merchants: list[tuple[uuid.UUID | None, str | None, str | None, Money]]  # id, name, country
    countries: list[tuple[str | None, Money]]
    recent: list[dict[str, Any]]
    needs_review: int
    possible_duplicates: int
    not_converted: int


class CategoryNotFound(LookupError):
    pass


class BadRange(ValueError):
    pass


class Aggregator:
    def __init__(
        self,
        db: Session,
        user_id: uuid.UUID,
        display_currency: str,
        countries: Sequence[str],
        source: Source = USER_TABLES,
    ) -> None:
        self.db = db
        self.user_id = user_id
        self.source = source
        self.display = DisplayConverter(db, display_currency, source.fx_rates)
        self.countries = [c.upper() for c in countries]
        self.base = self._included()
        self._cash: list[cash.Unaccounted] | None = None

    # --- Building blocks ---

    def _included(self) -> CTE:
        """The invoices that count as spend, with their spend day. Also their rate, category, and
        a restaurant bill's tip and service charge as printed (for Insights, S-23.1), and its tax
        total and the GST parts it prints (for Tax paid, S-23.2)."""
        if self.source.views:
            return self._included_from_view()
        uploaded_day = cast(func.timezone("UTC", Document.created_at), Date)
        category = Invoice.extras["category"].astext

        def restaurant(name: str) -> Any:
            """A restaurant bill's printed charge, as the admin view gives it (migration 0044)."""
            return case((category == RESTAURANT, Invoice.extras["category_fields"][name].astext))

        def gst(name: str) -> Any:
            """A GST part as printed, as the admin view gives it (migration 0045)."""
            return Invoice.extras["type_fields"][name].astext.label(f"gst_{name}")

        query = (
            select(
                Invoice.id,
                Invoice.merchant_id,
                Invoice.country,
                Invoice.currency,
                Invoice.grand_total,
                Invoice.grand_total_aed.label("aed"),
                func.coalesce(Invoice.date, uploaded_day).label("day"),
                Invoice.created_at,
                Invoice.fx_rate,
                category.label("category"),
                restaurant("tip").label("tip"),
                restaurant("service_charge").label("service_charge"),
                Invoice.tax_total,
                *(gst(name) for name in GST_PARTS),
            )
            .join(
                Document,
                and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
            )
            .where(
                Invoice.user_id == self.user_id,
                Document.status.in_(INCLUDED),
                Invoice.counts_in_totals.is_(True),
                Invoice.grand_total_aed.is_not(None),
            )
        )
        if self.countries:
            query = query.where(Invoice.country.in_(self.countries))
        return query.cte("included")

    def _included_from_view(self) -> CTE:
        """`_included` from `admin_spending_invoices`, which has the spend day already."""
        v = views.INVOICES.c
        query = select(
            v.id,
            v.merchant_id,
            v.country,
            v.currency,
            v.grand_total,
            v.grand_total_aed.label("aed"),
            v.spend_day.label("day"),
            v.created_at,
            v.fx_rate,
            v.category,
            v.restaurant_tip.label("tip"),
            v.restaurant_service_charge.label("service_charge"),
            v.tax_total,
            *(v[f"gst_{name}"] for name in GST_PARTS),
        ).where(
            v.user_id == self.user_id,
            v.document_status.in_(INCLUDED),
            v.counts_in_totals.is_(True),
            v.grand_total_aed.is_not(None),
        )
        if self.countries:
            query = query.where(v.country.in_(self.countries))
        return query.cte("included")

    def _between(self, start: dt.date, end: dt.date) -> Any:
        return and_(self.base.c.day >= start, self.base.c.day <= end)

    def _buckets(self, rows: Iterable[Any]) -> dict[Any, Bucket]:
        """Rows of (key, day, aed, count) summed per key, with display amounts per day."""
        buckets: dict[Any, Bucket] = {}
        for key, day, aed, count in rows:
            bucket = buckets.setdefault(key, Bucket(key))
            bucket.money.add(aed, self.display.total(None, None, aed, day))
            bucket.count += count
        return buckets

    def unaccounted_cash(self, start: dt.date, end: dt.date) -> list[cash.Unaccounted]:
        """Cash withdrawn and not matched by cash receipts (S-27.4), per withdrawal, between the
        dates and in the chosen countries. None for an admin: the views hold no transactions."""
        if self.source.views:
            return []
        if self._cash is None:
            self._cash = cash.unaccounted(
                cash.withdrawals_of(self.db, self.user_id),
                cash.receipts_of(self.db, self.user_id),
            )
        return [
            u
            for u in self._cash
            if start <= u.day <= end and (not self.countries or u.country in self.countries)
        ]

    # --- Totals ---

    def daily(self, start: dt.date, end: dt.date) -> dict[dt.date, Bucket]:
        rows = self.db.execute(
            select(self.base.c.day, self.base.c.day, func.sum(self.base.c.aed), func.count())
            .where(self._between(start, end))
            .group_by(self.base.c.day)
        ).all()
        return self._buckets(rows)

    @staticmethod
    def total(days: dict[dt.date, Bucket], start: dt.date, end: dt.date) -> tuple[Money, int]:
        money, count = Money(), 0
        for day, bucket in days.items():
            if start <= day <= end:
                money.add(bucket.money.aed, bucket.money.display)
                count += bucket.count
        return money.rounded(), count

    def trend(self, days: dict[dt.date, Bucket], end: dt.date) -> list[tuple[dt.date, Money]]:
        months = [add_months(end, n) for n in range(-(TREND_MONTHS - 1), 1)]
        result = []
        for first in months:
            last = add_months(first, 1) - dt.timedelta(days=1)
            result.append((first, self.total(days, first, last)[0]))
        return result

    # --- Breakdowns ---

    def by_merchant(
        self, start: dt.date, end: dt.date
    ) -> list[tuple[Any, str | None, str | None, Money]]:
        rows = self.db.execute(
            select(
                self.base.c.merchant_id,
                self.base.c.day,
                func.sum(self.base.c.aed),
                func.count(),
            )
            .where(self._between(start, end))
            .group_by(self.base.c.merchant_id, self.base.c.day)
        ).all()
        top = sorted(self._buckets(rows).values(), key=_largest)[:TOP_MERCHANTS]
        ids = [b.key for b in top if b.key is not None]
        m = self.source.merchants.c
        found = {
            row.id: row
            for row in self.db.execute(select(m.id, m.name, m.country).where(m.id.in_(ids)))
        }
        result = []
        for b in top:
            merchant = found.get(b.key)
            name, country = (merchant.name, merchant.country) if merchant else (None, None)
            result.append((b.key, name, country, b.money.rounded()))
        return result

    def by_country(
        self, start: dt.date, end: dt.date, extra: Iterable[Any] = ()
    ) -> list[tuple[Any, Money]]:
        """Spend per country; `extra` adds rows of (country, day, aed, count)."""
        rows = self.db.execute(
            select(self.base.c.country, self.base.c.day, func.sum(self.base.c.aed), func.count())
            .where(self._between(start, end))
            .group_by(self.base.c.country, self.base.c.day)
        ).all()
        rows = [*rows, *extra]
        return [
            (b.key, b.money.rounded()) for b in sorted(self._buckets(rows).values(), key=_largest)
        ]

    def by_category(
        self, start: dt.date, end: dt.date, parent_id: uuid.UUID | None
    ) -> tuple[CategoryNode | None, list[tuple[CategoryNode | None, bool, Money]]]:
        c = self.source.categories.c
        nodes = {
            row.id: CategoryNode(row.id, row.parent_id, row.name)
            for row in self.db.execute(select(c.id, c.parent_id, c.name))
        }
        parent = None
        if parent_id is not None:
            parent = nodes.get(parent_id)
            if parent is None:
                raise CategoryNotFound(parent_id)
        has_children = {node.parent_id for node in nodes.values()}

        # Each line's share of its invoice: line_total / the invoice's line totals of the same sign
        # as its total. A purchase's discount lines are left out; a refund (S-22.2), stored
        # negative, is shared by its negative lines, so it reduces the categories it refunds.
        li = self.source.line_items.c
        sign = func.sign(li.line_total)
        lines = (
            select(
                li.invoice_id,
                li.category_id,
                li.line_total,
                sign.label("sign"),
                func.sum(li.line_total)
                .over(partition_by=(li.invoice_id, sign))
                .label("lines_total"),
            )
            .where(li.user_id == self.user_id, li.line_total != 0)
            .cte("lines")
        )
        amount = case(
            (lines.c.invoice_id.is_(None), self.base.c.aed),
            else_=self.base.c.aed * lines.c.line_total / lines.c.lines_total,
        )
        joined = and_(
            lines.c.invoice_id == self.base.c.id, lines.c.sign == func.sign(self.base.c.aed)
        )
        rows = self.db.execute(
            select(lines.c.category_id, self.base.c.day, func.sum(amount), literal(0))
            .select_from(self.base.outerjoin(lines, joined))
            .where(self._between(start, end))
            .group_by(lines.c.category_id, self.base.c.day)
        ).all()

        rolled: dict[uuid.UUID | None, Money] = defaultdict(Money)
        for leaf, money in ((b.key, b.money) for b in self._buckets(rows).values()):
            bucket = _bucket_under(nodes, leaf, parent_id)
            if not isinstance(bucket, _Outside):
                rolled[bucket].add(money.aed, money.display)
        items = []
        for key, money in sorted(rolled.items(), key=lambda kv: (-kv[1].aed, str(kv[0]))):
            node = nodes.get(key) if key is not None else None
            drill = key is not None and key != parent_id and key in has_children
            items.append((node, drill, money.rounded()))
        return parent, items

    def recent(self, start: dt.date, end: dt.date) -> list[dict[str, Any]]:
        merchants = self.source.merchants
        rows = self.db.execute(
            select(self.base, merchants.c.name.label("merchant"))
            .outerjoin(merchants, merchants.c.id == self.base.c.merchant_id)
            .where(self._between(start, end))
            .order_by(self.base.c.day.desc(), self.base.c.created_at.desc(), self.base.c.id.desc())
            .limit(RECENT)
        ).all()
        return [
            {
                "id": row.id,
                "date": row.day,
                "merchant": row.merchant,
                "currency": row.currency,
                "grand_total": row.grand_total,
                "aed": row.aed,
                "display": self.display.total(row.grand_total, row.currency, row.aed, row.day),
            }
            for row in rows
        ]

    # --- Alerts (all time, whatever the filters) ---

    def alerts(self) -> tuple[int, int, int]:
        if self.source.views:
            return self._alerts_from_views()
        needs_review = self.db.scalar(
            select(func.count())
            .select_from(Invoice)
            .join(
                Document,
                and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
            )
            .where(
                Invoice.user_id == self.user_id,
                Document.status == DocumentStatus.NEEDS_REVIEW.value,
            )
        )
        not_converted = self.db.scalar(
            select(func.count())
            .select_from(Invoice)
            .join(
                Document,
                and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
            )
            .where(
                Invoice.user_id == self.user_id,
                Document.status.in_(INCLUDED),
                Invoice.counts_in_totals.is_(True),
                Invoice.grand_total.is_not(None),
                Invoice.grand_total_aed.is_(None),
            )
        )
        # Near-duplicates only (S-17.4): a `duplicate` with an invoice. An exact re-upload is
        # certain, not "possible", and has no invoice.
        duplicates = self.db.scalar(
            select(func.count())
            .select_from(Invoice)
            .join(
                Document,
                and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
            )
            .where(
                Invoice.user_id == self.user_id,
                Document.status == DocumentStatus.DUPLICATE.value,
            )
        )
        return needs_review or 0, duplicates or 0, not_converted or 0

    def _alerts_from_views(self) -> tuple[int, int, int]:
        """`alerts` from the admin spending views (the invoices view holds only invoices whose
        document is `processed` or `needs_review`)."""
        v = views.INVOICES.c
        needs_review = self.db.scalar(
            select(func.count()).where(
                v.user_id == self.user_id,
                v.document_status == DocumentStatus.NEEDS_REVIEW.value,
            )
        )
        not_converted = self.db.scalar(
            select(func.count()).where(
                v.user_id == self.user_id,
                v.counts_in_totals.is_(True),
                v.grand_total.is_not(None),
                v.grand_total_aed.is_(None),
            )
        )
        d = views.DOCUMENTS.c
        duplicates = self.db.scalar(
            select(func.count()).where(d.user_id == self.user_id, d.near_duplicate.is_(True))
        )
        return needs_review or 0, duplicates or 0, not_converted or 0


class _Outside:
    """A line that isn't under the category being drilled into."""


_OUTSIDE = _Outside()


def _bucket_under(
    nodes: dict[uuid.UUID, CategoryNode], leaf: uuid.UUID | None, parent_id: uuid.UUID | None
) -> uuid.UUID | _Outside | None:
    """Where a line in category `leaf` is counted when showing the children of `parent_id` (top
    level when None): the ancestor of `leaf` (or `leaf`) that is a direct child of `parent_id`,
    `parent_id` itself for a line sitting on it, None for uncategorised at the top level, and
    `_OUTSIDE` when the line isn't under `parent_id`."""
    if leaf is None or leaf not in nodes:  # uncategorised, or its category was just removed
        return None if parent_id is None else _OUTSIDE
    if leaf == parent_id:
        return parent_id
    seen: set[uuid.UUID] = set()
    current = nodes[leaf]
    while current.id not in seen:
        seen.add(current.id)
        if current.parent_id == parent_id:
            return current.id
        if current.parent_id is None or current.parent_id not in nodes:
            return _OUTSIDE
        current = nodes[current.parent_id]
    return _OUTSIDE


def _largest(bucket: Bucket) -> tuple[Decimal, str]:
    return -bucket.money.aed, str(bucket.key)


def overview(
    db: Session,
    user_id: uuid.UUID,
    display_currency: str,
    date_from: dt.date | None,
    date_to: dt.date | None,
    countries: Sequence[str] = (),
    category_id: uuid.UUID | None = None,
    source: Source = USER_TABLES,
) -> Overview:
    now = today()
    default_from, default_to = default_range(now)
    start = date_from or default_from
    end = date_to or default_to
    if start > end:
        raise BadRange(start, end)
    agg = Aggregator(db, user_id, display_currency, countries, source)

    # One per-day query covers the cards, the trend and the chosen range.
    trend_start = add_months(end, -(TREND_MONTHS - 1))
    window_start = min(start, trend_start, dt.date(now.year, 1, 1))
    window_end = max(end, now, add_months(end, 1) - dt.timedelta(days=1))
    days = agg.daily(window_start, window_end)
    unaccounted = agg.unaccounted_cash(window_start, window_end)
    for day, bucket in agg._buckets((u.day, u.day, u.aed, 0) for u in unaccounted).items():
        days.setdefault(day, Bucket(day)).money.add(bucket.money.aed, bucket.money.display)

    in_range, count = agg.total(days, start, end)
    in_range_cash = [u for u in unaccounted if start <= u.day <= end]
    parent, nodes = agg.by_category(start, end, category_id)
    categories = [(node, drill, money, False) for node, drill, money in nodes]
    if parent is None and in_range_cash:
        cash_days = agg._buckets((u.day, u.day, u.aed, 0) for u in in_range_cash)
        money = agg.total(cash_days, start, end)[0]
        categories.append((None, False, money, True))
        categories.sort(key=lambda item: -item[2].aed)  # stable: ties keep their order
    needs_review, duplicates, not_converted = agg.alerts()
    return Overview(
        date_from=start,
        date_to=end,
        display_currency=agg.display.currency,
        this_month=agg.total(days, month_start(now), now)[0],
        year_to_date=agg.total(days, dt.date(now.year, 1, 1), now)[0],
        in_range=in_range,
        invoice_count=count,
        trend=agg.trend(days, end),
        category_parent=parent,
        categories=categories,
        merchants=agg.by_merchant(start, end),
        countries=agg.by_country(start, end, ((u.country, u.day, u.aed, 0) for u in in_range_cash)),
        recent=agg.recent(start, end),
        needs_review=needs_review,
        possible_duplicates=duplicates,
        not_converted=not_converted,
    )

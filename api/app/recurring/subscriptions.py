"""Subscriptions with their renewal dates: the Recurring tab's subscriptions list (S-21.3, §11).

Worked out from invoices when the tab is read; nothing is stored. Charges are the invoices that
count as spend (as on the Overview: `app.overview.service.Aggregator`) from the last
`HISTORY_DAYS`.

- **A subscription charge** is an invoice whose document kind or category is `subscription`
  (`schemas/categories/subscription.v1.json`), or whose lines are mostly (by positive
  `line_total`) in the "Subscriptions" category or under it.
- **A merchant with a monthly or yearly pattern** counts too: its last 3 charges about a month
  apart (25 to 37 days), or its last 2 about a year apart (350 to 380 days), each within 20% of
  the latest in the same currency. Utility and telecom bills (category `utility`, or lines mostly
  under "Utilities and telecom") are left out: they are bills, not subscriptions.
- **One subscription** is one merchant's charges, split by the printed service when the merchant
  has several (Apple: iCloud+ and Apple Music). Charges without a service join the merchant's only
  service, if it has one.
- **Period:** the printed one (latest first), else the gaps between the latest charges
  (weekly, monthly, quarterly or yearly), else unknown.
- **Next renewal:** the printed renewal date when it is after the last charge, else the last
  charge plus one period. Unknown without either.
- **Ended:** no charge for `GRACE_DAYS` after the renewal was due (or, with no renewal date, none
  for `ENDED_UNKNOWN_DAYS`). Ended ones are listed after the others while their last charge is
  within `ENDED_SHOWN_DAYS`, and never counted in the total.
- **Amount:** the last charge's AED amount (and its own currency). The **monthly equivalent**
  converts it by period (weekly x 52 / 12, quarterly / 3, yearly / 12); the total adds up the
  subscriptions still running with a known period.

Category names are matched case-folded at the top of the tree ("Subscriptions", "Utilities and
telecom"); a renamed category is no longer used for detection. For an admin's "view as" the same
queries read the `admin_spending_*` views, whose subscription columns are filled only for
subscription bills (migration 0040).
"""

import calendar
import datetime as dt
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from itertools import pairwise
from typing import Any

from sqlalchemy import ColumnElement, and_, case, func, select
from sqlalchemy.orm import Session

from app.admin import views
from app.admin.views import USER_TABLES, Source
from app.models import Invoice
from app.overview import service as overview
from app.overview.service import Aggregator, Money

SUBSCRIPTION = "subscription"
UTILITY = "utility"
SUBSCRIPTIONS_CATEGORY = "subscriptions"
UTILITIES_CATEGORY = "utilities and telecom"

HISTORY_DAYS = 800  # two yearly charges and some
ENDED_SHOWN_DAYS = 400
ENDED_UNKNOWN_DAYS = 400
STABLE_WITHIN = Decimal("0.20")


class Period(StrEnum):
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    YEARLY = "yearly"


# Gap in days between charges, and how many charges in a row show the period.
GAPS: dict[Period, tuple[int, int]] = {
    Period.WEEKLY: (5, 9),
    Period.MONTHLY: (25, 37),
    Period.QUARTERLY: (80, 100),
    Period.YEARLY: (350, 380),
}
CHARGES_NEEDED: dict[Period, int] = {
    Period.WEEKLY: 3,
    Period.MONTHLY: 3,
    Period.QUARTERLY: 2,
    Period.YEARLY: 2,
}
# A merchant that isn't marked as a subscription shows only these patterns (the story's rule).
UNMARKED_PATTERNS = (Period.MONTHLY, Period.YEARLY)
GRACE_DAYS: dict[Period, int] = {
    Period.WEEKLY: 3,
    Period.MONTHLY: 10,
    Period.QUARTERLY: 20,
    Period.YEARLY: 30,
}
MONTHLY_FACTOR: dict[Period, Decimal] = {
    Period.WEEKLY: Decimal(52) / Decimal(12),
    Period.MONTHLY: Decimal(1),
    Period.QUARTERLY: Decimal(1) / Decimal(3),
    Period.YEARLY: Decimal(1) / Decimal(12),
}
_MONTHS: dict[Period, int] = {Period.MONTHLY: 1, Period.QUARTERLY: 3, Period.YEARLY: 12}


class Basis(StrEnum):
    """Where a period or renewal date came from."""

    INVOICE = "invoice"  # printed on the bill
    PATTERN = "pattern"  # from the gaps between charges
    ESTIMATED = "estimated"  # the last charge plus one period


@dataclass
class Charge:
    invoice_id: uuid.UUID
    merchant_id: uuid.UUID | None
    merchant: str | None
    day: dt.date
    currency: str | None
    grand_total: Decimal | None
    money: Money
    marked: bool  # a subscription bill by kind, category or lines
    utility: bool
    service: str | None
    plan: str | None
    period: Period | None
    renewal_date: dt.date | None


@dataclass
class Subscription:
    key: str
    name: str  # the service, else the merchant
    merchant: str | None
    plan: str | None
    period: Period | None
    period_source: Basis | None
    amount: Money  # the last charge
    original_amount: Decimal | None
    original_currency: str | None
    charges: int
    first_charged_on: dt.date
    last_charged_on: dt.date
    last_invoice_id: uuid.UUID
    next_renewal_on: dt.date | None
    renewal_source: Basis | None
    active: bool
    monthly: Money | None  # None: ended, or the period is unknown


@dataclass
class Subscriptions:
    items: list[Subscription]
    monthly_total: Money  # running subscriptions with a known period
    counted: int  # how many are in the total


def shift(day: dt.date, period: Period, times: int = 1) -> dt.date:
    """`day` moved on by `times` periods; a month end stays in range (31 Jan + 1 month = 28 Feb)."""
    if period is Period.WEEKLY:
        return day + dt.timedelta(days=7 * times)
    index = day.year * 12 + day.month - 1 + _MONTHS[period] * times
    year, month = divmod(index, 12)
    last = calendar.monthrange(year, month + 1)[1]
    return dt.date(year, month + 1, min(day.day, last))


def subscriptions(
    db: Session,
    user_id: uuid.UUID,
    display_currency: str,
    source: Source = USER_TABLES,
) -> Subscriptions:
    now = overview.today()
    agg = Aggregator(db, user_id, display_currency, (), source)
    charges = _charges(agg, now)
    items = [s for group in _groups(charges) if (s := _subscription(group, now)) is not None]
    items.sort(key=_order)
    total = Money()
    counted = 0
    for item in items:
        if item.monthly is not None:
            total.add(item.monthly.aed, item.monthly.display)
            counted += 1
    return Subscriptions(items=items, monthly_total=total.rounded(), counted=counted)


def _order(s: Subscription) -> tuple[Any, ...]:
    if s.active:
        renewal = s.next_renewal_on or dt.date.max
        return (0, renewal, s.name.casefold(), s.key)
    return (1, -s.last_charged_on.toordinal(), s.name.casefold(), s.key)


# --- Reading the charges ---


def _subtree(rows: Iterable[Any], root_name: str) -> set[uuid.UUID]:
    """Ids of the top-level category named `root_name` (case ignored) and everything under it."""
    children: dict[uuid.UUID | None, list[uuid.UUID]] = defaultdict(list)
    roots = []
    for row in rows:
        children[row.parent_id].append(row.id)
        if row.parent_id is None and row.name.casefold() == root_name:
            roots.append(row.id)
    found: set[uuid.UUID] = set()
    todo = list(roots)
    while todo:
        node = todo.pop()
        if node not in found:
            found.add(node)
            todo.extend(children.get(node, ()))
    return found


def _fields(source: Source) -> tuple[Any, list[ColumnElement[Any]], ColumnElement[Any]]:
    """The relation holding the invoice's kind, category and subscription fields, those columns
    (labelled), and its id column. Category fields are read only for subscription bills, as the
    admin view does."""
    if source.views:
        v = views.INVOICES.c
        return (
            views.INVOICES,
            [
                v.doc_kind.label("doc_kind"),
                v.category.label("category"),
                v.subscription_service.label("service"),
                v.subscription_plan.label("plan"),
                v.subscription_period.label("period"),
                v.subscription_renewal_date.label("renewal_date"),
            ],
            v.id,
        )
    category = Invoice.extras["category"].astext
    is_subscription = category == SUBSCRIPTION

    def field(name: str) -> ColumnElement[Any]:
        value = Invoice.extras["category_fields"][name].astext
        return func.nullif(case((is_subscription, value)), "")

    return (
        Invoice.__table__,
        [
            Invoice.doc_kind.label("doc_kind"),
            category.label("category"),
            field("service").label("service"),
            field("plan").label("plan"),
            field("period").label("period"),
            field("renewal_date").label("renewal_date"),
        ],
        Invoice.__table__.c.id,
    )


def _charges(agg: Aggregator, now: dt.date) -> list[Charge]:
    source = agg.source
    c = source.categories.c
    categories = agg.db.execute(select(c.id, c.parent_id, c.name)).all()
    subscription_ids = _subtree(categories, SUBSCRIPTIONS_CATEGORY)
    utility_ids = _subtree(categories, UTILITIES_CATEGORY)

    li = source.line_items.c
    positive = li.line_total > 0
    lines = (
        select(
            li.invoice_id,
            func.sum(li.line_total).filter(positive).label("total"),
            func.coalesce(
                func.sum(li.line_total).filter(positive, li.category_id.in_(subscription_ids)), 0
            ).label("subscription"),
            func.coalesce(
                func.sum(li.line_total).filter(positive, li.category_id.in_(utility_ids)), 0
            ).label("utility"),
        )
        .where(li.user_id == agg.user_id)
        .group_by(li.invoice_id)
        .subquery("lines")
    )
    invoices, fields, invoice_id = _fields(source)
    base = agg.base
    m = source.merchants.c
    rows = agg.db.execute(
        select(
            base.c.id,
            base.c.merchant_id,
            m.name.label("merchant"),
            base.c.day,
            base.c.currency,
            base.c.grand_total,
            base.c.aed,
            lines.c.total,
            lines.c.subscription,
            lines.c.utility,
            *fields,
        )
        .select_from(base)
        .join(invoices, invoice_id == base.c.id)
        .outerjoin(lines, lines.c.invoice_id == base.c.id)
        .outerjoin(source.merchants, m.id == base.c.merchant_id)
        .where(and_(base.c.day >= now - dt.timedelta(days=HISTORY_DAYS), base.c.day <= now))
        .order_by(base.c.day, base.c.created_at, base.c.id)
    ).all()
    charges = []
    for row in rows:
        lines_total = row.total or Decimal(0)
        charges.append(
            Charge(
                invoice_id=row.id,
                merchant_id=row.merchant_id,
                merchant=row.merchant,
                day=row.day,
                currency=row.currency,
                grand_total=row.grand_total,
                money=Money(
                    row.aed,
                    agg.display.total(row.grand_total, row.currency, row.aed, row.day),
                ),
                marked=SUBSCRIPTION in (row.doc_kind, row.category)
                or _mostly(row.subscription, lines_total),
                utility=row.category == UTILITY or _mostly(row.utility, lines_total),
                service=_text(row.service),
                plan=_text(row.plan),
                period=_period(row.period),
                renewal_date=_date(row.renewal_date),
            )
        )
    return charges


def _mostly(part: Decimal | None, total: Decimal) -> bool:
    return total > 0 and part is not None and part * 2 > total


def _text(value: str | None) -> str | None:
    value = " ".join(value.split()) if value else None
    return value or None


def _period(value: str | None) -> Period | None:
    try:
        return Period(value) if value else None
    except ValueError:
        return None


def _date(value: str | None) -> dt.date | None:
    try:
        return dt.date.fromisoformat(value) if value else None
    except ValueError:
        return None


# --- Grouping and working out each subscription ---


def _groups(charges: Sequence[Charge]) -> list[list[Charge]]:
    """Charges per merchant, split by service when the merchant has several (see the module)."""
    by_merchant: dict[str, list[Charge]] = defaultdict(list)
    for charge in charges:
        merchant = str(charge.merchant_id) if charge.merchant_id else f"invoice:{charge.invoice_id}"
        by_merchant[merchant].append(charge)
    groups: list[list[Charge]] = []
    for merchant_charges in by_merchant.values():
        services = {c.service.casefold() for c in merchant_charges if c.service}
        only = next(iter(services)) if len(services) == 1 else None
        by_service: dict[str | None, list[Charge]] = defaultdict(list)
        for charge in merchant_charges:
            service = charge.service.casefold() if charge.service else only
            by_service[service].append(charge)
        groups.extend(by_service.values())
    return groups


def _pattern(charges: Sequence[Charge], periods: Iterable[Period], stable: bool) -> Period | None:
    """The period the latest charges repeat at, one charge per day; with `stable`, only when their
    amounts are close to the latest's, in the same currency."""
    days: dict[dt.date, Charge] = {}
    for charge in charges:
        days[charge.day] = charge  # the latest charge of a day
    ordered = [days[d] for d in sorted(days)]
    for period in periods:
        recent = ordered[-CHARGES_NEEDED[period] :]
        if len(recent) < CHARGES_NEEDED[period]:
            continue
        low, high = GAPS[period]
        gaps = [(b.day - a.day).days for a, b in pairwise(recent)]
        if not all(low <= gap <= high for gap in gaps):
            continue
        if stable and not _stable(recent):
            continue
        return period
    return None


def _stable(charges: Sequence[Charge]) -> bool:
    latest = charges[-1]
    if latest.grand_total is None or latest.grand_total <= 0:
        return False
    for charge in charges:
        if charge.currency != latest.currency or charge.grand_total is None:
            return False
        if abs(charge.grand_total - latest.grand_total) > latest.grand_total * STABLE_WITHIN:
            return False
    return True


def _subscription(charges: list[Charge], now: dt.date) -> Subscription | None:
    last = charges[-1]
    period: Period | None
    period_source: Basis | None
    if any(c.marked for c in charges):
        printed = next((c.period for c in reversed(charges) if c.period), None)
        if printed is not None:
            period, period_source = printed, Basis.INVOICE
        else:
            period = _pattern(charges, Period, stable=False)
            period_source = Basis.PATTERN if period else None
    else:
        if any(c.utility for c in charges):
            return None
        period = _pattern(charges, UNMARKED_PATTERNS, stable=True)
        if period is None:
            return None
        period_source = Basis.PATTERN

    renewal, renewal_source = _next_renewal(last, period)
    if renewal is not None and period is not None:
        active = now <= renewal + dt.timedelta(days=GRACE_DAYS[period])
    elif renewal is not None:
        active = now <= renewal + dt.timedelta(days=GRACE_DAYS[Period.MONTHLY])
    else:
        active = (now - last.day).days <= ENDED_UNKNOWN_DAYS
    if not active and (now - last.day).days > ENDED_SHOWN_DAYS:
        return None

    monthly = None
    if active and period is not None:
        factor = MONTHLY_FACTOR[period]
        display = None if last.money.display is None else last.money.display * factor
        monthly = Money(last.money.aed * factor, display).rounded()

    service = next((c.service for c in reversed(charges) if c.service), None)
    plan = next((c.plan for c in reversed(charges) if c.plan), None)
    merchant_key = last.merchant_id or last.invoice_id
    return Subscription(
        key=f"{merchant_key}:{service.casefold() if service else ''}",
        name=service or last.merchant or "Unknown merchant",
        merchant=last.merchant,
        plan=plan,
        period=period,
        period_source=period_source,
        amount=last.money.rounded(),
        original_amount=last.grand_total,
        original_currency=last.currency,
        charges=len({c.invoice_id for c in charges}),
        first_charged_on=charges[0].day,
        last_charged_on=last.day,
        last_invoice_id=last.invoice_id,
        next_renewal_on=renewal,
        renewal_source=renewal_source,
        active=active,
        monthly=monthly,
    )


def _next_renewal(last: Charge, period: Period | None) -> tuple[dt.date | None, Basis | None]:
    if last.renewal_date is not None and last.renewal_date > last.day:
        return last.renewal_date, Basis.INVOICE
    if period is not None:
        return shift(last.day, period), Basis.ESTIMATED
    return None, None

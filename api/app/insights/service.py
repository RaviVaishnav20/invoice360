"""Dining, merchants and platforms for the Insights tab (S-23.1, architecture §11-12).

Spend is counted as the Overview counts it (`app.overview.service`): the same invoices, each on its
spend day, in AED, with display amounts worked out per day. Every read takes a date range (default:
the last 12 calendar months).

- **Dining** is an invoice that `is_dining` (`app.insights.dining`), counted in full: a restaurant
  bill's tax, service charge and tip belong to the meal. A **visit** is one with a positive
  amount, so a refund lowers spend but isn't a visit. The **average bill** is spend over visits.
  **Tips and service charges** are a restaurant bill's printed `tip` and `service_charge`, in AED
  at the invoice's own rate. Monthly figures cover each calendar month of the range.
- **Top merchants**: the 10 known merchants with the most spend, with their visits (invoices with a
  positive amount), average bill and last visit.
- **Platforms**: merchants that name a platform (Amazon, Uber…), grouped by platform and, inside
  it, by the invoice's country, so Amazon AE and Amazon IN sit side by side. A country's original
  amount is given when all its invoices share one currency.

Every query filters on `user_id` and runs in the user's session; for an admin's "view as" (S-15.2)
the same code reads the admin spending views as `app_admin` (`source=ADMIN_VIEWS`).
"""

import datetime as dt
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.admin.views import USER_TABLES, Source
from app.insights.dining import RESTAURANT, is_dining
from app.overview import service as overview
from app.overview.service import ZERO, Aggregator, BadRange, Money, add_months, month_start

TOP_MERCHANTS = 10
BASE_CURRENCY = "AED"

__all__ = ["BadRange", "Dining", "Merchants", "dining", "merchants"]


@dataclass
class Tally:
    """Spend (not yet rounded) and how many purchases (invoices with a positive amount) made it."""

    spend: Money = field(default_factory=Money)
    visits: int = 0

    def add(self, aed: Decimal, display: Decimal | None) -> None:
        self.spend.add(aed, display)
        if aed > 0:
            self.visits += 1

    @property
    def average(self) -> Money | None:
        if self.visits == 0:
            return None
        display = None if self.spend.display is None else self.spend.display / self.visits
        return Money(self.spend.aed / self.visits, display).rounded()


@dataclass
class DiningMonth:
    month: dt.date  # the first of the month
    tally: Tally


@dataclass
class Dining:
    date_from: dt.date
    date_to: dt.date
    display_currency: str
    tally: Tally
    tips: Money
    service_charges: Money
    months: list[DiningMonth]


@dataclass
class MerchantRow:
    id: uuid.UUID
    name: str
    country: str | None
    platform: str | None
    tally: Tally
    last_visit: dt.date | None  # None: refunds only


@dataclass
class PlatformCountry:
    country: str | None
    tally: Tally
    currencies: set[str | None] = field(default_factory=set)
    original: Decimal = ZERO  # sum of printed totals; meaningful with one currency only

    @property
    def currency(self) -> str | None:
        """The one currency its invoices are in; None when they mix currencies."""
        return next(iter(self.currencies)) if len(self.currencies) == 1 else None


@dataclass
class Platform:
    name: str
    tally: Tally
    countries: list[PlatformCountry]


@dataclass
class Merchants:
    date_from: dt.date
    date_to: dt.date
    display_currency: str
    top: list[MerchantRow]
    platforms: list[Platform]


def date_range(date_from: dt.date | None, date_to: dt.date | None) -> tuple[dt.date, dt.date]:
    default_from, default_to = overview.default_range(overview.today())
    start, end = date_from or default_from, date_to or default_to
    if start > end:
        raise BadRange(start, end)
    return start, end


def included_rows(agg: Aggregator, start: dt.date, end: dt.date) -> list[Any]:
    base = agg.base
    return list(
        agg.db.execute(
            select(base).where(base.c.day >= start, base.c.day <= end).order_by(base.c.day)
        ).all()
    )


def _charge(text: str | None) -> Decimal | None:
    """A printed charge ("12.50"); None when missing or not a number."""
    if text is None:
        return None
    try:
        amount = Decimal(text.strip())
    except (InvalidOperation, AttributeError):
        return None
    return amount if amount.is_finite() and amount > 0 else None


def in_aed(amount: Decimal, row: Any) -> Decimal | None:
    rate: Decimal | None = row.fx_rate
    if rate is not None:
        return amount * rate
    return amount if row.currency == BASE_CURRENCY else None


def dining(
    db: Session,
    user_id: uuid.UUID,
    display_currency: str,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    source: Source = USER_TABLES,
) -> Dining:
    start, end = date_range(date_from, date_to)
    agg = Aggregator(db, user_id, display_currency, (), source)
    rows = included_rows(agg, start, end)

    # Lines decide dining for invoices that aren't a restaurant's.
    li = source.line_items.c
    unsure = [row.id for row in rows if row.category != RESTAURANT]
    lines: dict[uuid.UUID, list[Any]] = defaultdict(list)
    if unsure:
        for line in db.execute(
            select(li.invoice_id, li.line_total, li.purchase_nature).where(
                li.user_id == user_id, li.invoice_id.in_(unsure)
            )
        ):
            lines[line.invoice_id].append(line)

    total, tips, service = Tally(), Money(), Money()
    by_month: dict[dt.date, Tally] = defaultdict(Tally)
    for row in rows:
        if not is_dining(row.category, lines.get(row.id, [])):
            continue
        display = agg.display.total(None, None, row.aed, row.day)
        total.add(row.aed, display)
        by_month[month_start(row.day)].add(row.aed, display)
        if row.category != RESTAURANT:
            continue
        for printed, into in ((row.tip, tips), (row.service_charge, service)):
            amount = _charge(printed)
            aed = in_aed(amount, row) if amount is not None else None
            if aed is not None:
                into.add(aed, agg.display.total(None, None, aed, row.day))

    months = []
    first, last = month_start(start), month_start(end)
    while first <= last:
        tally = by_month.get(first, Tally())
        months.append(DiningMonth(first, tally))
        first = add_months(first, 1)
    return Dining(
        date_from=start,
        date_to=end,
        display_currency=agg.display.currency,
        tally=total,
        tips=tips.rounded(),
        service_charges=service.rounded(),
        months=months,
    )


def merchants(
    db: Session,
    user_id: uuid.UUID,
    display_currency: str,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    source: Source = USER_TABLES,
) -> Merchants:
    start, end = date_range(date_from, date_to)
    agg = Aggregator(db, user_id, display_currency, (), source)
    rows = [row for row in included_rows(agg, start, end) if row.merchant_id is not None]

    m = source.merchants.c
    ids = list({row.merchant_id for row in rows})
    known = {
        row.id: row
        for row in db.execute(select(m.id, m.name, m.country, m.platform).where(m.id.in_(ids)))
    }

    by_merchant: dict[uuid.UUID, Tally] = defaultdict(Tally)
    last_visit: dict[uuid.UUID, dt.date] = {}
    platform_names: dict[str, str] = {}
    by_platform: dict[str, dict[str | None, PlatformCountry]] = defaultdict(dict)
    for row in rows:
        merchant = known.get(row.merchant_id)
        if merchant is None:
            continue
        display = agg.display.total(None, None, row.aed, row.day)
        by_merchant[row.merchant_id].add(row.aed, display)
        if row.aed > 0:
            last_visit[row.merchant_id] = max(last_visit.get(row.merchant_id, row.day), row.day)
        name = (merchant.platform or "").strip()
        if not name:
            continue
        key = name.casefold()
        platform_names.setdefault(key, name)
        country = by_platform[key].setdefault(row.country, PlatformCountry(row.country, Tally()))
        country.tally.add(row.aed, display)
        country.currencies.add(row.currency)
        country.original += row.grand_total if row.grand_total is not None else ZERO

    def largest(item: tuple[Any, Tally]) -> tuple[Decimal, str]:
        return -item[1].spend.aed, str(item[0])

    top = []
    for merchant_id, tally in sorted(by_merchant.items(), key=largest)[:TOP_MERCHANTS]:
        merchant = known[merchant_id]
        top.append(
            MerchantRow(
                id=merchant_id,
                name=merchant.name,
                country=merchant.country,
                platform=merchant.platform,
                tally=tally,
                last_visit=last_visit.get(merchant_id),
            )
        )

    platforms = []
    for key, countries in by_platform.items():
        overall = Tally()
        for country in countries.values():
            overall.spend.add(country.tally.spend.aed, country.tally.spend.display)
            overall.visits += country.tally.visits
        ordered = sorted(countries.values(), key=lambda c: (-c.tally.spend.aed, c.country or ""))
        platforms.append(Platform(platform_names[key], overall, ordered))
    platforms.sort(key=lambda p: (-len(p.countries), -p.tally.spend.aed, p.name.casefold()))
    return Merchants(
        date_from=start,
        date_to=end,
        display_currency=agg.display.currency,
        top=top,
        platforms=platforms,
    )

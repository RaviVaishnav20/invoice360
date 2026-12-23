"""Dining, merchants and platforms for the Insights tab (S-23.1, architecture §11-12).

Spend is counted as the Overview counts it (`app.overview.service`), from the spend ledger
(S-29.1, `app.ledger`): each purchase (an invoice, or statement-only spend) on its spend day, in
AED, with display amounts worked out per day. An invoice paid by a linked charge counts what was
charged: its FX and bank fees are added to it. Every read takes a date range (default: the last 12
calendar months).

- **Dining** is an invoice that `is_dining` (`app.insights.dining`), or a statement row in a
  category whose purchase type is dining (statement-only spend has no lines), counted in full: a
  restaurant
  bill's tax, service charge and tip belong to the meal. A **visit** is one with a positive
  amount, so a refund lowers spend but isn't a visit. The **average bill** is spend over visits.
  **Tips and service charges** are a restaurant bill's printed `tip` and `service_charge`, in AED
  at the invoice's own rate. Monthly figures cover each calendar month of the range.
- **Top merchants**: the 10 merchants with the most spend, with their visits (purchases with a
  positive amount), average bill and last visit. A statement row's merchant is its name; it joins
  an invoice merchant of the same name (case aside), as on the Overview.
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
from app.ledger import PURCHASES, Kind, charged
from app.models import Category, PurchaseNature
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
    id: uuid.UUID | None  # None: a name only statement rows give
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
    """The invoice lines that count as spend between the dates, at the reference rate."""
    base = agg.base
    return list(
        agg.db.execute(
            select(base)
            .where(base.c.kind == Kind.INVOICE.value, base.c.day >= start, base.c.day <= end)
            .order_by(base.c.day)
        ).all()
    )


def purchase_rows(agg: Aggregator, start: dt.date, end: dt.date) -> list[Any]:
    """The purchases (invoices and statement rows) between the dates. An invoice's `aed` is what
    was charged for it: its FX and bank fees are added."""
    base = agg.base
    fees, amount = charged(base)
    columns = [c for c in base.c if c.name != "aed"]
    return list(
        agg.db.execute(
            select(*columns, amount.label("aed"))
            .select_from(base.outerjoin(fees, fees.c.invoice_id == base.c.id))
            .where(base.c.kind.in_(PURCHASES), base.c.day >= start, base.c.day <= end)
            .order_by(base.c.day)
        ).all()
    )


def _dining_categories(agg: Aggregator) -> set[uuid.UUID]:
    """Categories whose purchase type is dining (the admin views hold no statement rows)."""
    if agg.source.views:
        return set()
    return set(
        agg.db.scalars(
            select(Category.id).where(
                Category.default_purchase_nature == PurchaseNature.DINING.value
            )
        )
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
    rows = purchase_rows(agg, start, end)
    dining_categories = _dining_categories(agg)

    # Lines decide dining for invoices that aren't a restaurant's.
    li = source.line_items.c
    unsure = [row.id for row in rows if row.id is not None and row.category != RESTAURANT]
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
        if row.id is None:  # a statement row
            if row.category_id not in dining_categories:
                continue
        elif not is_dining(row.category, lines.get(row.id, [])):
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
    rows = [
        row
        for row in purchase_rows(agg, start, end)
        if row.merchant_id is not None or row.merchant is not None
    ]

    m = source.merchants.c
    ids = list({row.merchant_id for row in rows if row.merchant_id is not None})
    known = {
        row.id: row
        for row in db.execute(select(m.id, m.name, m.country, m.platform).where(m.id.in_(ids)))
    }
    by_name: dict[str, list[uuid.UUID]] = defaultdict(list)
    for merchant in known.values():
        by_name[merchant.name.casefold()].append(merchant.id)

    def key_of(row: Any) -> uuid.UUID | str | None:
        """The merchant's id, or for a statement row's name the one merchant of that name, else
        the name itself."""
        if row.merchant_id is not None:
            return row.merchant_id if row.merchant_id in known else None
        same = by_name.get(row.merchant.casefold(), [])
        return same[0] if len(same) == 1 else row.merchant

    by_merchant: dict[uuid.UUID | str, Tally] = defaultdict(Tally)
    last_visit: dict[uuid.UUID | str, dt.date] = {}
    platform_names: dict[str, str] = {}
    by_platform: dict[str, dict[str | None, PlatformCountry]] = defaultdict(dict)
    for row in rows:
        key = key_of(row)
        if key is None:
            continue
        display = agg.display.total(None, None, row.aed, row.day)
        by_merchant[key].add(row.aed, display)
        if row.aed > 0:
            last_visit[key] = max(last_visit.get(key, row.day), row.day)
        named = known.get(key) if isinstance(key, uuid.UUID) else None
        name = ((named.platform if named else None) or "").strip()
        if not name or row.id is None:  # platforms: invoices only
            continue
        platform = name.casefold()
        platform_names.setdefault(platform, name)
        country = by_platform[platform].setdefault(
            row.country, PlatformCountry(row.country, Tally())
        )
        country.tally.add(row.aed, display)
        country.currencies.add(row.currency)
        country.original += row.grand_total if row.grand_total is not None else ZERO

    def largest(item: tuple[Any, Tally]) -> tuple[Decimal, str]:
        return -item[1].spend.aed, str(item[0])

    top = []
    for key, tally in sorted(by_merchant.items(), key=largest)[:TOP_MERCHANTS]:
        if isinstance(key, str):
            top.append(MerchantRow(None, key, None, None, tally, last_visit.get(key)))
            continue
        merchant = known[key]
        top.append(
            MerchantRow(
                id=key,
                name=merchant.name,
                country=merchant.country,
                platform=merchant.platform,
                tally=tally,
                last_visit=last_visit.get(key),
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

"""Store exchange rates and convert between currencies (S-12.1, architecture §6.2).

**AED value of a currency on a date.** Every conversion goes through AED, the base currency:

- `AED` is 1, and `USD` is always `AED_PER_USD` (the AED is pegged to the dollar).
- Otherwise the newest row for the currency dated on or before the date, at most
  `FX_MAX_AGE_DAYS` earlier, is used. ECB publishes on business days only, so a weekend or a
  holiday gets the rate of the business day before it (Friday's for a Saturday).
  - an `ecb` row (units per EUR): AED per unit = USD per EUR * 3.6725 / units per EUR, with the
    USD rate of the same day. `EUR` itself uses the day's USD row: AED per EUR = USD per EUR *
    3.6725.
  - a `manual` row is already AED per unit.
  - When both sources have a row for the same date, the admin's manual rate wins. A newer ECB rate
    still wins over an older manual one.

`rate(db, on, from, to)` = AED value of `from` ÷ AED value of `to`: how many units of `to` one unit
of `from` buys. It returns the rate with the date and source it came from, so a caller can store
what it used (S-12.2), or raises `NoRate`.

Writes need an unscoped (system) session: `fx_rates` refuses writes from a request scoped to a
user (row-level security).
"""

import datetime as dt
import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Any

from sqlalchemy import Row, case, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from sqlalchemy.sql import FromClause

from app.config import get_settings
from app.fx.ecb import EcbRates
from app.models import FxRate, FxSource

AED = "AED"
USD = "USD"
EUR = "EUR"
AED_PER_USD = Decimal("3.6725")
PEGGED = (AED, USD)  # never stored: their AED value is fixed

# Significant digits kept in a rate returned by `rate()`.
RATE_DIGITS = 12
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_CHUNK = 2000


class NoRate(LookupError):
    """No rate for this currency on this date (or close enough before it)."""


@dataclass(frozen=True)
class AedValue:
    """AED per 1 unit of `currency`, from a rate dated `rate_date`."""

    currency: str
    aed: Decimal
    rate_date: dt.date
    source: str  # "ecb", "manual" or "peg"


@dataclass(frozen=True)
class Rate:
    """Units of `to_currency` per 1 unit of `from_currency` on `on`. `rate_date` is the date of the
    older of the two rates used (the one furthest from `on`); `source` is "ecb", "manual", "peg",
    or "ecb+manual" when the two sides came from different sources."""

    from_currency: str
    to_currency: str
    on: dt.date
    rate: Decimal
    rate_date: dt.date
    source: str


def normalise_currency(value: str) -> str:
    code = value.strip().upper()
    if not _CURRENCY.match(code):
        raise ValueError(f"Not a currency code: {value!r}")
    return code


# --- Writes ---


def _upsert(db: Session, rows: list[dict[str, object]]) -> None:
    for start in range(0, len(rows), _CHUNK):
        stmt = insert(FxRate).values(rows[start : start + _CHUNK])
        stmt = stmt.on_conflict_do_update(
            index_elements=[FxRate.currency, FxRate.rate_date, FxRate.source],
            set_={"rate": stmt.excluded.rate, "updated_at": func.now()},
            where=FxRate.rate.is_distinct_from(stmt.excluded.rate),
        )
        db.execute(stmt)


def store_ecb(db: Session, rates: EcbRates, since: dt.date | None = None) -> int:
    """Save ECB rates (units per EUR) dated on or after `since`. Safe to repeat: a rate already
    stored is updated in place, never duplicated. Returns how many rates were given. The caller
    commits."""
    rows: list[dict[str, object]] = [
        {"rate_date": day, "currency": currency, "source": FxSource.ECB.value, "rate": value}
        for day, values in sorted(rates.items())
        if since is None or day >= since
        for currency, value in sorted(values.items())
        if currency != AED and _CURRENCY.match(currency)
    ]
    _upsert(db, rows)
    return len(rows)


def set_manual(db: Session, currency: str, on: dt.date, aed_per_unit: Decimal) -> FxRate:
    """Save (or replace) the admin's rate for `currency` on `on`: AED per 1 unit. The caller
    commits."""
    currency = normalise_currency(currency)
    if currency in PEGGED:
        raise ValueError(f"{currency} is pegged and can't be entered by hand.")
    if not aed_per_unit.is_finite() or aed_per_unit <= 0:
        raise ValueError("The rate must be more than 0.")
    _upsert(
        db,
        [
            {
                "rate_date": on,
                "currency": currency,
                "source": FxSource.MANUAL.value,
                "rate": aed_per_unit,
            }
        ],
    )
    row = db.scalars(
        select(FxRate).where(
            FxRate.currency == currency,
            FxRate.rate_date == on,
            FxRate.source == FxSource.MANUAL.value,
        )
    ).one()
    db.refresh(row)
    return row


def latest_ecb_date(db: Session, before: dt.date | None = None) -> dt.date | None:
    """The newest date with ECB rates (strictly before `before`, when given)."""
    query = select(func.max(FxRate.rate_date)).where(FxRate.source == FxSource.ECB.value)
    if before is not None:
        query = query.where(FxRate.rate_date < before)
    return db.scalar(query)


def oldest_ecb_date(db: Session) -> dt.date | None:
    """The oldest date with ECB rates."""
    return db.scalar(select(func.min(FxRate.rate_date)).where(FxRate.source == FxSource.ECB.value))


# --- Reads ---


# Reads take the relation holding the rates: `fx_rates`, or the admin view of it (S-15.2).
RATES: FromClause = FxRate.__table__


def _newest(
    db: Session, currency: str, on: dt.date, oldest: dt.date, table: FromClause = RATES
) -> Row[Any, Any, Any] | None:
    c = table.c
    manual_first = case((c.source == FxSource.MANUAL.value, 0), else_=1)
    return db.execute(
        select(c.rate_date, c.source, c.rate)
        .where(c.currency == currency, c.rate_date <= on, c.rate_date >= oldest)
        .order_by(c.rate_date.desc(), manual_first)
        .limit(1)
    ).first()


def _ecb_usd(db: Session, day: dt.date, table: FromClause = RATES) -> Decimal | None:
    c = table.c
    value: Decimal | None = db.scalar(
        select(c.rate).where(
            c.currency == USD,
            c.rate_date == day,
            c.source == FxSource.ECB.value,
        )
    )
    return value


def aed_value(db: Session, currency: str, on: dt.date, table: FromClause = RATES) -> AedValue:
    """AED per 1 unit of `currency` on `on` (see the module docstring). Raises `NoRate`.
    `table` is where the rates are read from (`RATES` unless an admin view replaces it)."""
    currency = normalise_currency(currency)
    if currency == AED:
        return AedValue(currency, Decimal(1), on, "peg")
    if currency == USD:
        return AedValue(currency, AED_PER_USD, on, "peg")

    oldest = on - dt.timedelta(days=get_settings().fx_max_age_days)
    row = _newest(db, currency, on, oldest, table)
    if currency == EUR:
        # EUR has no row of its own in the ECB file (it is the base): the day's USD row gives
        # AED per EUR directly. A manual EUR rate of the same date or newer still wins.
        usd_row = _newest(db, USD, on, oldest, table)  # USD is only ever an ECB row
        if usd_row is not None and (row is None or usd_row.rate_date > row.rate_date):
            with localcontext() as ctx:
                ctx.prec = 28
                aed = usd_row.rate * AED_PER_USD
            return AedValue(currency, aed, usd_row.rate_date, FxSource.ECB.value)
    if row is None:
        raise NoRate(f"No {currency} rate between {oldest} and {on}.")
    if row.source == FxSource.MANUAL.value:
        return AedValue(currency, row.rate, row.rate_date, row.source)

    usd_per_eur = _ecb_usd(db, row.rate_date, table)
    if usd_per_eur is None:
        raise NoRate(f"No ECB USD rate on {row.rate_date} to derive AED from.")
    with localcontext() as ctx:
        ctx.prec = 28
        aed = usd_per_eur * AED_PER_USD / row.rate
    return AedValue(currency, aed, row.rate_date, row.source)


def _combined_source(sources: Iterable[str]) -> str:
    real = sorted({s for s in sources if s != "peg"})
    if not real:
        return "peg"
    return "+".join(real)


def rate(
    db: Session, on: dt.date, from_currency: str, to_currency: str, table: FromClause = RATES
) -> Rate:
    """Units of `to_currency` that 1 unit of `from_currency` buys on `on`, through AED, rounded to
    `RATE_DIGITS` significant digits. Raises `NoRate`, or `ValueError` for a bad currency code."""
    source = aed_value(db, from_currency, on, table)
    target = aed_value(db, to_currency, on, table)
    with localcontext() as ctx:
        ctx.prec = 28
        exact = source.aed / target.aed
        ctx.prec = RATE_DIGITS
        value = +exact
    return Rate(
        from_currency=source.currency,
        to_currency=target.currency,
        on=on,
        rate=value,
        rate_date=min(source.rate_date, target.rate_date),
        source=_combined_source((source.source, target.source)),
    )

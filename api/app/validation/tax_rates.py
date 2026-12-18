"""The dated tax-rate table (architecture §6.3).

Each period lists the rates a line may print for one country, from `valid_from` (inclusive) to
`valid_to` (exclusive, None for open-ended). A rate is allowed when it is one of the period's
standard rates or listed special rates. To add a change in law, end the current period and add a
new one; never edit a past period, because old invoices are checked against it.

India's GST 2.0 reform took effect on 22 Sep 2025: the 12% and 28% slabs went, and 40% was added
for luxury and sin goods.
"""

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal


@dataclass(frozen=True)
class TaxPeriod:
    country: str
    valid_from: dt.date | None  # None: since before any invoice we keep
    valid_to: dt.date | None  # exclusive; None: still in force
    standard: frozenset[Decimal]
    special: dict[Decimal, str] = field(default_factory=dict)  # rate → what it applies to

    def covers(self, day: dt.date) -> bool:
        return (self.valid_from is None or day >= self.valid_from) and (
            self.valid_to is None or day < self.valid_to
        )

    @property
    def allowed(self) -> frozenset[Decimal]:
        return self.standard | frozenset(self.special)


def _rates(*values: str) -> frozenset[Decimal]:
    return frozenset(Decimal(v) for v in values)


GST_REFORM = dt.date(2025, 9, 22)

# Rates both before and after the reform.
_INDIA_SPECIAL = {
    Decimal("0"): "exempt or nil-rated goods and services",
    Decimal("0.1"): "supplies to merchant exporters",
    Decimal("0.25"): "rough precious and semi-precious stones",
    Decimal("1"): "affordable housing",
    Decimal("1.5"): "cut and polished diamonds",
    Decimal("3"): "gold, silver and jewellery",
}

TAX_PERIODS: tuple[TaxPeriod, ...] = (
    TaxPeriod(
        country="AE",
        valid_from=None,
        valid_to=None,
        standard=_rates("5"),
        special={Decimal("0"): "zero-rated or exempt supplies"},
    ),
    TaxPeriod(
        country="IN",
        valid_from=None,
        valid_to=GST_REFORM,
        standard=_rates("5", "12", "18", "28"),
        special=_INDIA_SPECIAL,
    ),
    TaxPeriod(
        country="IN",
        valid_from=GST_REFORM,
        valid_to=None,
        standard=_rates("5", "18", "40"),
        special=_INDIA_SPECIAL,
    ),
)


def period_for(country: str | None, day: dt.date) -> TaxPeriod | None:
    """The rates in force in `country` on `day`, or None when the table doesn't cover it."""
    for period in TAX_PERIODS:
        if period.country == country and period.covers(day):
            return period
    return None

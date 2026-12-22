"""Tax paid: GST and VAT totals by month and country (S-23.2, architecture §11).

The invoices are the ones the Overview counts (`app.overview.service`), each on its spend day, over
a date range (default: the last 12 calendar months). An invoice's tax is its printed `tax_total`
(VAT, or every GST part added), else the sum of the GST parts it prints. It is shared out as:

- **cgst, sgst, igst, cess**: the GST parts an Indian tax invoice prints (`app.insights.gst`).
- **gst**: an Indian invoice's tax not printed as a part ("GST, not split"), e.g. a receipt that
  prints only a total.
- **vat**: a UAE invoice's tax not printed as a part.
- **tax**: any other country's tax not printed as a part.

So the parts of an invoice always add up to its tax. A refund's `tax_total` is stored negative
(`app.pipeline.save.as_refund`) but its parts keep their printed sign, so they take the sign of
`tax_total` (else of `grand_total`). Each amount is kept in the invoice's currency and in AED at the
invoice's own rate. Figures are grouped by country and currency, then by calendar month.
"""

import csv
import datetime as dt
import io
import uuid
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy.orm import Session

from app.admin.views import USER_TABLES, Source
from app.insights.gst import GST_PARTS
from app.insights.service import date_range, in_aed, included_rows
from app.overview.service import ZERO, Aggregator, _fils, month_start

INDIA, UAE = "IN", "AE"
NOT_SPLIT_GST, VAT, OTHER_TAX = "gst", "vat", "tax"
KINDS = (*GST_PARTS, NOT_SPLIT_GST, VAT, OTHER_TAX)


@dataclass
class TaxAmount:
    """An amount of tax in the invoices' own currency and in AED (not yet rounded)."""

    original: Decimal = ZERO
    aed: Decimal = ZERO

    def add(self, original: Decimal, aed: Decimal) -> None:
        self.original += original
        self.aed += aed

    def rounded(self) -> "TaxAmount":
        return TaxAmount(_fils(self.original), _fils(self.aed))


@dataclass
class TaxTotals:
    """Tax by kind (`KINDS`), only the kinds seen."""

    by_kind: dict[str, TaxAmount] = field(default_factory=dict)

    def add(self, kind: str, original: Decimal, aed: Decimal) -> None:
        self.by_kind.setdefault(kind, TaxAmount()).add(original, aed)

    @property
    def total(self) -> TaxAmount:
        total = TaxAmount()
        for amount in self.by_kind.values():
            total.add(amount.original, amount.aed)
        return total


@dataclass
class TaxMonth:
    month: dt.date  # the first of the month
    totals: TaxTotals
    invoices: int = 0


@dataclass
class TaxGroup:
    """The tax of one country's invoices in one currency."""

    country: str | None
    currency: str | None
    totals: TaxTotals
    months: list[TaxMonth]  # oldest first, only months with tax
    invoices: int = 0

    @property
    def kinds(self) -> list[str]:
        """The kinds of tax seen in this group, in `KINDS` order."""
        return [kind for kind in KINDS if kind in self.totals.by_kind]


@dataclass
class TaxPaid:
    date_from: dt.date
    date_to: dt.date
    groups: list[TaxGroup]  # most tax (in AED) first

    @property
    def total_aed(self) -> Decimal:
        return sum((group.totals.total.aed for group in self.groups), ZERO)


def _printed(text: Any) -> Decimal | None:
    """A printed amount ("12.50"); None when missing or not a number."""
    if text is None:
        return None
    try:
        amount = Decimal(str(text).strip())
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


def split(
    country: str | None,
    tax_total: Decimal | None,
    grand_total: Decimal | None,
    parts: Mapping[str, Any],
) -> dict[str, Decimal]:
    """An invoice's tax by kind, in its own currency. The amounts add up to its tax."""
    printed = {
        name: amount
        for name in GST_PARTS
        if (amount := _printed(parts.get(name))) is not None and amount != 0
    }
    sign = tax_total if tax_total is not None else grand_total
    if sign is not None and sign < 0:
        printed = {name: -abs(amount) for name, amount in printed.items()}
    tax = tax_total if tax_total is not None else sum(printed.values(), ZERO)
    rest = tax - sum(printed.values(), ZERO)
    if rest != 0:
        kind = {INDIA: NOT_SPLIT_GST, UAE: VAT}.get(country or "", OTHER_TAX)
        printed[kind] = rest
    return printed


def tax_paid(
    db: Session,
    user_id: uuid.UUID,
    display_currency: str,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    source: Source = USER_TABLES,
) -> TaxPaid:
    start, end = date_range(date_from, date_to)
    agg = Aggregator(db, user_id, display_currency, (), source)

    groups: dict[tuple[str | None, str | None], TaxGroup] = {}
    months: dict[tuple[str | None, str | None], dict[dt.date, TaxMonth]] = defaultdict(dict)
    for row in included_rows(agg, start, end):
        parts = {name: getattr(row, f"gst_{name}") for name in GST_PARTS}
        amounts = split(row.country, row.tax_total, row.grand_total, parts)
        if not amounts:
            continue
        rate = in_aed(Decimal(1), row)
        if rate is None:  # not reached: an invoice without a rate doesn't count as spend
            continue
        key = (row.country, row.currency)
        group = groups.setdefault(key, TaxGroup(row.country, row.currency, TaxTotals(), []))
        first = month_start(row.day)
        month = months[key].setdefault(first, TaxMonth(first, TaxTotals()))
        for kind, original in amounts.items():
            group.totals.add(kind, original, original * rate)
            month.totals.add(kind, original, original * rate)
        group.invoices += 1
        month.invoices += 1

    for key, group in groups.items():
        group.months = [months[key][first] for first in sorted(months[key])]
    ordered = sorted(
        groups.values(),
        key=lambda g: (-g.totals.total.aed, g.country or "~", g.currency or "~"),
    )
    return TaxPaid(date_from=start, date_to=end, groups=ordered)


def to_csv(result: TaxPaid) -> str:
    """One row per month, country and currency (in that order), every kind of tax in its own pair
    of columns: as printed and in AED."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    amount_columns = [name for kind in (*KINDS, "total") for name in (kind, f"{kind}_aed")]
    writer.writerow(["month", "country", "currency", "invoices", *amount_columns])
    rows = [(month, group) for group in result.groups for month in group.months]
    rows.sort(key=lambda r: (r[0].month, r[1].country or "~", r[1].currency or "~"))
    for month, group in rows:
        cells: list[str] = []
        for kind in KINDS:
            amount = month.totals.by_kind.get(kind, TaxAmount()).rounded()
            cells += [str(amount.original), str(amount.aed)]
        total = month.totals.total.rounded()
        cells += [str(total.original), str(total.aed)]
        writer.writerow(
            [
                month.month.strftime("%Y-%m"),
                group.country or "",
                group.currency or "",
                month.invoices,
                *cells,
            ]
        )
    return out.getvalue()

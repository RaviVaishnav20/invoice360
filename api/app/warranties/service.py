"""Warranties from invoices, or category defaults (S-20.1, architecture §11).

For each item of an invoice, worked out again whenever its line items, categories or purchase
types may have changed (`refresh_invoice_warranties`, called by
`app.categorise.nature.refresh_invoice_natures`):

- **Printed warranty.** The line's `warranty_months` (ecommerce and retail layers v2), else a
  period read from its `warranty` text ("1 Year Manufacturer Warranty" → 12). Invoices read with
  the ecommerce v1 layer have one invoice-level `warranty`: it applies to the durable items, or to
  the only item. Source `invoice`.
- **Default.** A durable item with no printed warranty gets `WARRANTY_DEFAULT_MONTHS` for its
  category (its own, then each parent up to the top). Source `default`.
- **Extended warranty lines.** A line is an extended warranty when the model says which line it
  covers (`extended_warranty_for`) or its description says so ("Extended warranty", "AppleCare",
  "protection plan"); it then covers the nearest item printed before it. The line gets
  `parent_line_id`, and its period becomes an `extended` warranty of the item it covers, starting
  when the item's own warranty ends. It gets no standard warranty of its own.
- **Dates.** A warranty starts on the delivery date if printed, otherwise the invoice date; an
  invoice with neither gets none. The return-by date is the printed one, else the delivery (or
  invoice) date plus the printed return window in days.

Rows from the invoice or a default are replaced each time; a `user` row is never touched, and an
item with a user row of a kind gets no other row of that kind. Running it twice writes the same
rows. Invoices left out of totals (an order screenshot replaced by its invoice, a payment proof)
still get rows here; views that list warranties leave those invoices out.
"""

import calendar
import datetime as dt
import logging
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Category, Invoice, LineItem, PurchaseNature, Warranty
from app.models.invoice import REFUND
from app.models.warranty import WarrantyKind, WarrantySource

log = logging.getLogger(__name__)

MAX_MONTHS = 600  # 50 years: anything longer is not a period ("lifetime" has none)
MAX_LINE_NO = 10_000

_NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "twelve": 12,
    "eighteen": 18,
    "twenty-four": 24,
}
_PERIOD = re.compile(
    r"\b(?P<n>\d{1,3}|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + r")"
    r"\s*-?\s*(?P<unit>years?|yrs?|months?|mths?|mos?)\b",
    re.IGNORECASE,
)
_EXTENDED = re.compile(
    r"\b(extended\s+warrant(y|ies)|warranty\s+extension|ext\.?\s+warranty|"
    r"protection\s+plan|care\s*pack|apple\s*care|care\s*\+|accidental\s+damage\s+protection)",
    re.IGNORECASE,
)
_PROVIDERS = (("manufacturer", "Manufacturer"), ("seller", "Seller"), ("brand", "Brand"))


def parse_months(text: str | None) -> int | None:
    """The period in months of a printed warranty, e.g. "1 Year Manufacturer Warranty" → 12,
    "6 months" → 6, "two-year" → 24. None when no period is printed (or it is not believable)."""
    if not text:
        return None
    match = _PERIOD.search(text)
    if match is None:
        return None
    raw = match["n"].casefold()
    count = int(raw) if raw.isdigit() else _NUMBER_WORDS[raw]
    months = count * 12 if match["unit"].casefold().startswith("y") else count
    return months if 0 < months <= MAX_MONTHS else None


def _positive(value: Any, maximum: int = MAX_MONTHS) -> int | None:
    """A whole number from 1 to `maximum` given by the model, else None."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 < value <= maximum else None


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _date(value: Any) -> dt.date | None:
    if isinstance(value, dt.date):
        return value
    if not isinstance(value, str):
        return None
    try:
        return dt.date.fromisoformat(value.strip())
    except ValueError:
        return None


def add_months(start: dt.date, months: int) -> dt.date:
    """`start` plus `months`, on the same day of the month or the month's last day."""
    total = start.month - 1 + months
    year, month = start.year + total // 12, total % 12 + 1
    return dt.date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def default_months(path: Sequence[str], defaults: Mapping[str, int]) -> int | None:
    """The default for a category path ("Electronics", "Laptop"): the deepest category that has
    one, names compared without case."""
    by_name = {name.casefold(): months for name, months in defaults.items()}
    for name in reversed(path):
        if (months := by_name.get(name.casefold())) is not None:
            return months
    return None


def provider_of(fields: Mapping[str, Any]) -> str | None:
    """The provider printed for the line, else one named in its warranty text."""
    if provider := _text(fields.get("warranty_provider")):
        return provider
    text = (_text(fields.get("warranty")) or "").casefold()
    return next((name for word, name in _PROVIDERS if word in text), None)


@dataclass(frozen=True)
class PlanLine:
    """What the plan needs from one line item."""

    line_no: int
    description: str
    nature: str | None
    category_path: tuple[str, ...]
    fields: Mapping[str, Any]  # the line's category fields (warranty, serial_no, …)


@dataclass(frozen=True)
class PlanInvoice:
    date: dt.date | None
    fields: Mapping[str, Any]  # the invoice's category fields (delivery_date, return_days, …)


@dataclass(frozen=True)
class PlannedWarranty:
    line_no: int  # the item covered
    kind: WarrantyKind
    source: WarrantySource
    period_months: int
    starts_on: dt.date
    ends_on: dt.date
    provider: str | None = None
    serial_no: str | None = None
    return_by: dt.date | None = None


@dataclass(frozen=True)
class Plan:
    parents: dict[int, int]  # extended warranty line → the line it covers
    warranties: list[PlannedWarranty]


def extended_parents(lines: Sequence[PlanLine]) -> dict[int, int]:
    """Each extended warranty line's covered item (line numbers). An item is never an extended
    warranty line itself."""
    numbers = {line.line_no for line in lines}
    extended = {
        line.line_no
        for line in lines
        if _positive(line.fields.get("extended_warranty_for"), MAX_LINE_NO) is not None
        or _EXTENDED.search(line.description)
    }
    parents: dict[int, int] = {}
    for line in lines:
        if line.line_no not in extended:
            continue
        stated = _positive(line.fields.get("extended_warranty_for"), MAX_LINE_NO)
        if stated in numbers and stated not in extended:
            parents[line.line_no] = stated
            continue
        before = [n for n in numbers - extended if n < line.line_no]
        if before:
            parents[line.line_no] = max(before)
    # Lines that look like warranties but cover nothing found still are not items.
    for line_no in extended - set(parents):
        parents[line_no] = 0
    return parents


def plan_warranties(
    invoice: PlanInvoice, lines: Sequence[PlanLine], defaults: Mapping[str, int]
) -> Plan:
    """The warranties of an invoice's items, and which lines are extended warranties."""
    parents = extended_parents(lines)
    found = {child: parent for child, parent in parents.items() if parent}
    delivered = _date(invoice.fields.get("delivery_date"))
    start = delivered or invoice.date
    if start is None:
        return Plan(found, [])
    printed_by = _date(invoice.fields.get("return_by"))
    days = _positive(invoice.fields.get("return_days"), 3650)
    return_by = printed_by or (start + dt.timedelta(days=days) if days else None)

    items = [line for line in lines if line.line_no not in parents]
    # Ecommerce v1 printed one warranty for the whole invoice.
    invoice_months = parse_months(_text(invoice.fields.get("warranty")))
    durable = [line for line in items if line.nature == PurchaseNature.DURABLE.value]
    invoice_wide = durable or (items if len(items) == 1 else [])
    # Ecommerce v1 also printed the serial number or IMEI once: it is the only item's.
    invoice_serial = (
        _text(invoice.fields.get("serial_no")) or _text(invoice.fields.get("imei"))
        if len(items) == 1
        else None
    )

    planned: dict[int, PlannedWarranty] = {}
    for line in items:
        months = _positive(line.fields.get("warranty_months")) or parse_months(
            _text(line.fields.get("warranty"))
        )
        source = WarrantySource.INVOICE
        provider = provider_of(line.fields)
        if months is None and invoice_months is not None and line in invoice_wide:
            months = invoice_months
            provider = provider_of({"warranty": invoice.fields.get("warranty")})
        if months is None and line.nature == PurchaseNature.DURABLE.value:
            months = default_months(line.category_path, defaults)
            source, provider = WarrantySource.DEFAULT, None
        if months is None:
            continue
        serial = (
            _text(line.fields.get("serial_no")) or _text(line.fields.get("imei")) or invoice_serial
        )
        planned[line.line_no] = PlannedWarranty(
            line_no=line.line_no,
            kind=WarrantyKind.STANDARD,
            source=source,
            period_months=months,
            starts_on=start,
            ends_on=add_months(start, months),
            provider=provider,
            serial_no=serial,
            return_by=return_by,
        )

    extended: dict[int, PlannedWarranty] = {}  # one per item: the first printed
    by_no = {line.line_no: line for line in lines}
    for child, parent in sorted(found.items()):
        line = by_no[child]
        months = (
            _positive(line.fields.get("warranty_months"))
            or parse_months(_text(line.fields.get("warranty")))
            or parse_months(line.description)
        )
        if months is None or parent in extended:
            continue
        own = planned.get(parent)
        begins = own.ends_on if own is not None else start
        extended[parent] = PlannedWarranty(
            line_no=parent,
            kind=WarrantyKind.EXTENDED,
            source=WarrantySource.INVOICE,
            period_months=months,
            starts_on=begins,
            ends_on=add_months(begins, months),
            provider=provider_of(line.fields),
        )
    return Plan(found, [*planned.values(), *extended.values()])


def category_paths(db: Session) -> dict[uuid.UUID, tuple[str, ...]]:
    """Every category's path of names from the top ("Electronics", "Laptop")."""
    rows = db.execute(select(Category.id, Category.parent_id, Category.name)).all()
    parent = {row.id: row.parent_id for row in rows}
    name = {row.id: row.name for row in rows}
    paths: dict[uuid.UUID, tuple[str, ...]] = {}
    for row in rows:
        path: list[str] = []
        node: uuid.UUID | None = row.id
        seen: set[uuid.UUID] = set()
        while node is not None and node not in seen and node in name:
            seen.add(node)
            path.append(name[node])
            node = parent.get(node)
        paths[row.id] = tuple(reversed(path))
    return paths


def _fields(extras: Mapping[str, Any] | None) -> Mapping[str, Any]:
    value = (extras or {}).get("category_fields")
    return value if isinstance(value, dict) else {}


def refresh_invoice_warranties(db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID) -> int:
    """Work out the invoice's warranties and extended warranty links again; returns the number
    of warranty rows written. The caller commits."""
    invoice = db.scalars(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.user_id == user_id)
    ).one_or_none()
    if invoice is None:
        return 0
    # A refund's lines are items given back, not bought (S-22.2): they get no warranty.
    lines = (
        []
        if invoice.doc_kind == REFUND
        else db.scalars(
            select(LineItem)
            .where(LineItem.invoice_id == invoice_id, LineItem.user_id == user_id)
            .order_by(LineItem.line_no)
        ).all()
    )
    paths = category_paths(db) if lines else {}
    plan = plan_warranties(
        PlanInvoice(invoice.date, _fields(invoice.extras)),
        [
            PlanLine(
                line_no=line.line_no,
                description=line.description_raw,
                nature=line.purchase_nature,
                category_path=paths.get(line.category_id, ()) if line.category_id else (),
                fields=_fields(line.extras),
            )
            for line in lines
        ],
        get_settings().warranty_default_months,
    )

    by_no = {line.line_no: line for line in lines}
    for line in lines:
        parent = by_no.get(plan.parents.get(line.line_no, 0))
        line.parent_line_id = parent.id if parent is not None else None

    kept = {
        (row.line_item_id, row.kind)
        for row in db.execute(
            select(Warranty.line_item_id, Warranty.kind).where(
                Warranty.invoice_id == invoice_id,
                Warranty.source == WarrantySource.USER.value,
            )
        )
    }
    db.execute(
        delete(Warranty).where(
            Warranty.invoice_id == invoice_id, Warranty.source != WarrantySource.USER.value
        )
    )
    rows = [
        {
            "user_id": user_id,
            "invoice_id": invoice_id,
            "line_item_id": by_no[w.line_no].id,
            "kind": w.kind.value,
            "source": w.source.value,
            "period_months": w.period_months,
            "starts_on": w.starts_on,
            "ends_on": w.ends_on,
            "provider": w.provider,
            "serial_no": w.serial_no,
            "return_by": w.return_by,
        }
        for w in plan.warranties
        if (by_no[w.line_no].id, w.kind.value) not in kept
    ]
    if rows:
        db.execute(insert(Warranty), rows)
    db.flush()
    log.info("warranties: invoice %s has %d warranty row(s)", invoice_id, len(rows))
    return len(rows)

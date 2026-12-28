"""The validators (S-7.4, architecture §6.3).

Each validator reads a saved invoice (its row, line items and extras) and returns the problems it
found, keyed by field path: `grand_total`, `line_items/0/tax_rate` (0-based, in printed order),
`extras/type_fields/gstin`. Validators read the saved rows rather than the raw answer, so they can
be run again after a user corrects a field (S-8.2).

A validator that has nothing to check (no total printed, a country without a rate table) is
`skip`, not a pass and not a failure.

`validate_invoice` runs them all and returns the JSON stored in `invoices.validation`:

    {"version": 1, "passed": false,
     "checks": {"totals": "fail", "line_sum": "pass", "tax_rates": "skip", …},
     "fields": {"grand_total": [{"check": "totals", "message": "…"}]}}

When the lines add up to more than they should and leaving out lines that repeat a nearby line
makes them match, `totals` or `line_sum` also flags each repeat (`line_items/5`): a receipt read
from overlapping photos may have lines counted twice (S-7.5).

Messages are short and shown to the user; they may quote amounts, so never log them.
"""

import datetime as dt
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from itertools import product
from typing import Any, Literal

from app.models import Invoice, LineItem
from app.validation.tax_ids import gstin_problem, trn_problem
from app.validation.tax_rates import period_for

VERSION = 1

# Totals may differ from the sum of their parts by AED 0.05 or 1%, whichever is larger (§6.3).
ABSOLUTE_TOLERANCE = Decimal("0.05")
RELATIVE_TOLERANCE = Decimal("0.01")

MAX_AGE_YEARS = 15
# A receipt dated the day after its upload is a time zone, not a mistake (India is UTC+5:30).
FUTURE_GRACE = dt.timedelta(days=1)

COUNTRY_CURRENCIES = {"AE": "AED", "IN": "INR"}

# Category fields charged on top of the subtotal (restaurant layer). A tip may be written on
# after the printed total, so the total is also tried without it.
ADDED_CHARGES = ("service_charge", "municipality_fee")
OPTIONAL_CHARGES = ("tip",)
# Paid by someone else: the printed total may be before or after it (pharmacy layer).
PAID_BY_OTHERS = ("insurance_covered",)

# A line repeating one at most this many lines before it may come from overlapping photos.
REPEAT_WINDOW = 5

Status = Literal["pass", "fail", "skip"]
CENT = Decimal("0.01")


@dataclass(frozen=True)
class Problem:
    field: str
    message: str


@dataclass(frozen=True)
class Context:
    """What the validators need besides the invoice."""

    received_on: dt.date  # the day the document was uploaded


@dataclass(frozen=True)
class Outcome:
    status: Status
    problems: tuple[Problem, ...] = ()


SKIP = Outcome("skip")
PASS = Outcome("pass")


def _fail(*problems: Problem) -> Outcome:
    return Outcome("fail", problems)


def _money(value: Decimal) -> str:
    return f"{value.quantize(CENT):,}"


def close_enough(value: Decimal, target: Decimal) -> bool:
    tolerance = max(ABSOLUTE_TOLERANCE, abs(target) * RELATIVE_TOLERANCE)
    return abs(value - target) <= tolerance


def _amount(value: Any) -> Decimal | None:
    """A category-field amount ("15.00") as a Decimal; None when absent or not a number."""
    if value is None or isinstance(value, bool | float):
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


def _category_fields(invoice: Invoice) -> dict[str, Any]:
    fields = (invoice.extras or {}).get("category_fields")
    return fields if isinstance(fields, dict) else {}


def _charges(invoice: Invoice, names: Iterable[str]) -> Decimal:
    fields = _category_fields(invoice)
    return sum((_amount(fields.get(name)) or Decimal(0) for name in names), Decimal(0))


def shipping_is_a_line(invoice: Invoice, lines: Iterable[LineItem]) -> bool:
    """The shipping amount is also one of the lines (S-34.33), so the lines and any subtotal hold
    it already. A Flipkart fee invoice is nothing but such lines: "Delivery Charges 112.01"."""
    if not invoice.shipping:
        return False
    return any(line.line_total == invoice.shipping for line in lines)


def expected_totals(
    invoice: Invoice, base: Decimal, *, shipping_included: bool = False
) -> list[Decimal]:
    """Every grand total the printed parts can add up to, from `base` (the subtotal, or the sum of
    the lines when no subtotal is printed).

    Receipts differ in what their subtotal includes, so each variant is tried: tax added or already
    included, discount subtracted or already taken off (Amazon prints the discount but its
    subtotal is after it; a grocery receipt may print it as a negative line too), an optional tip,
    and an amount paid by insurance. With `shipping_included` (it is one of the lines), shipping is
    also tried as part of `base`.
    """
    tax = invoice.tax_total or Decimal(0)
    discount = invoice.discount or Decimal(0)
    shipping = invoice.shipping or Decimal(0)
    charges = _charges(invoice, ADDED_CHARGES)
    optional = _charges(invoice, OPTIONAL_CHARGES)
    insurance = _charges(invoice, PAID_BY_OTHERS)
    totals = []
    for with_shipping, with_tax, less_discount, with_optional, less_insurance in product(
        (True, False) if shipping_included else (True,),
        (True, False),
        (True, False),
        (True, False),
        (False, True),
    ):
        total = base + charges
        total += shipping if with_shipping else 0
        total += tax if with_tax else 0
        total -= discount if less_discount else 0
        total += optional if with_optional else 0
        total -= insurance if less_insurance else 0
        totals.append(total)
    return totals


def _line_sum(lines: Sequence[LineItem]) -> Decimal | None:
    """The sum of every line's total; None when there are no lines or one has no total."""
    if not lines or any(line.line_total is None for line in lines):
        return None
    return sum((line.line_total for line in lines if line.line_total is not None), Decimal(0))


def _line_key(line: LineItem) -> tuple[str, Decimal | None, Decimal | None]:
    return (" ".join(line.description_raw.split()).casefold(), line.qty, line.line_total)


def repeated_lines(lines: Sequence[LineItem]) -> list[tuple[int, int]]:
    """(index, index of the earlier line it repeats) for every line equal (same description,
    quantity and total) to one at most `REPEAT_WINDOW` lines before it.

    A receipt photographed in overlapping parts (S-7.5) can have the lines at the bottom of one
    part read again at the top of the next. Only nearby lines count, as an overlap is short."""
    found: list[tuple[int, int]] = []
    for i, line in enumerate(lines):
        key = _line_key(line)
        for j in range(i - 1, max(-1, i - 1 - REPEAT_WINDOW), -1):
            if _line_key(lines[j]) == key:
                found.append((i, j))
                break
    return found


def double_counted(lines: Sequence[LineItem], targets: Iterable[Decimal]) -> list[Problem]:
    """When the lines add up to more than every target, and leaving out the lines that repeat an
    earlier one makes them match one, a problem for each repeated line; otherwise none."""
    total = _line_sum(lines)
    repeats = repeated_lines(lines)
    if total is None or not repeats:
        return []
    targets = list(targets)
    extra = sum((lines[i].line_total or Decimal(0) for i, _ in repeats), Decimal(0))
    if not all(total > target for target in targets):
        return []
    if not any(close_enough(total - extra, target) for target in targets):
        return []  # something else is wrong too: don't point at the repeats
    return [
        Problem(f"line_items/{i}", f"Looks counted twice: same as line {j + 1}.")
        for i, j in repeats
    ]


def check_totals(invoice: Invoice, lines: Sequence[LineItem], context: Context) -> Outcome:
    """Subtotal + tax + shipping + charges - discount = grand total (§6.3). Uses the sum of the
    lines when no subtotal is printed."""
    if invoice.grand_total is None:
        return _fail(Problem("grand_total", "Total couldn't be read."))
    base = _line_sum(lines) if invoice.subtotal is None else invoice.subtotal
    if base is None:
        return SKIP
    totals = expected_totals(invoice, base, shipping_included=shipping_is_a_line(invoice, lines))
    if any(close_enough(total, invoice.grand_total) for total in totals):
        return PASS
    repeats: list[Problem] = []
    if invoice.subtotal is None:
        # The base is the line sum: the line sums that would give the printed total, one per
        # variant, and whether leaving out repeated lines reaches one.
        wanted = [invoice.grand_total - (total - base) for total in totals]
        repeats = double_counted(lines, wanted)
    return _fail(
        Problem(
            "grand_total",
            f"Total doesn't add up: the parts come to {_money(totals[0])}, "
            f"but {_money(invoice.grand_total)} is printed."
            + (" Some lines look counted twice." if repeats else ""),
        ),
        *repeats,
    )


def check_line_sum(invoice: Invoice, lines: Sequence[LineItem], context: Context) -> Outcome:
    """The lines add up to the printed subtotal (tax and discount either included or not). When
    no subtotal is printed, `check_totals` compares the lines with the grand total instead."""
    total = _line_sum(lines)
    if total is None or invoice.subtotal is None:
        return SKIP
    tax = invoice.tax_total or Decimal(0)
    discount = invoice.discount or Decimal(0)
    candidates = [
        invoice.subtotal + t - d for t, d in product((Decimal(0), tax), (Decimal(0), discount))
    ]
    if any(close_enough(total, candidate) for candidate in candidates):
        return PASS
    repeats = double_counted(lines, candidates)
    return _fail(
        Problem(
            "line_items",
            f"Lines add up to {_money(total)}, but the subtotal is {_money(invoice.subtotal)}."
            + (" Some lines look counted twice." if repeats else ""),
        ),
        *repeats,
    )


def _rate_text(rate: Decimal) -> str:
    return f"{rate.normalize():f}%"


def check_tax_rates(invoice: Invoice, lines: Sequence[LineItem], context: Context) -> Outcome:
    """Each printed line rate is one the country charged on the invoice's date (§6.3)."""
    rated = [(i, line.tax_rate) for i, line in enumerate(lines) if line.tax_rate is not None]
    if not rated:
        return SKIP
    period = period_for(invoice.country, invoice.date or context.received_on)
    if period is None:
        return SKIP
    allowed = period.allowed
    problems = [
        Problem(
            f"line_items/{i}/tax_rate",
            f"{_rate_text(rate)} isn't a tax rate in {invoice.country} on this date.",
        )
        for i, rate in rated
        if rate not in allowed
    ]
    return _fail(*problems) if problems else PASS


def check_date(invoice: Invoice, lines: Sequence[LineItem], context: Context) -> Outcome:
    """Printed, not after the upload, and not more than 15 years old (§6.3)."""
    if invoice.date is None:
        return _fail(Problem("date", "Date couldn't be read."))
    if invoice.date > context.received_on + FUTURE_GRACE:
        return _fail(Problem("date", "Date is in the future."))
    received = context.received_on
    try:
        oldest = received.replace(year=received.year - MAX_AGE_YEARS)
    except ValueError:  # 29 February
        oldest = received.replace(year=received.year - MAX_AGE_YEARS, day=28)
    if invoice.date < oldest:
        return _fail(Problem("date", f"Date is more than {MAX_AGE_YEARS} years old."))
    return PASS


def check_currency(invoice: Invoice, lines: Sequence[LineItem], context: Context) -> Outcome:
    """The currency is the country's own. A country we don't keep rules for (a trip abroad) is
    taken as it is."""
    expected = COUNTRY_CURRENCIES.get(invoice.country or "")
    if invoice.currency is None or expected is None:
        return SKIP
    if invoice.currency == expected:
        return PASS
    return _fail(
        Problem(
            "currency",
            f"{invoice.currency} is unusual for a bill from {invoice.country}; "
            f"expected {expected}.",
        )
    )


# Extras whose name ends with one of these hold a tax ID: `gstin`, `seller_gstin`, `trn`, …
TAX_ID_CHECKS: dict[str, Callable[[str], str | None]] = {"gstin": gstin_problem, "trn": trn_problem}


def _tax_ids(invoice: Invoice) -> list[tuple[str, str, str]]:
    """(field path, kind, value) for every tax ID in the invoice's extras."""
    found = []
    for group in ("category_fields", "type_fields"):
        fields = (invoice.extras or {}).get(group)
        if not isinstance(fields, dict):
            continue
        for name, value in fields.items():
            if not isinstance(value, str) or not value.strip():
                continue
            for kind in TAX_ID_CHECKS:
                if name == kind or name.endswith(f"_{kind}"):
                    found.append((f"extras/{group}/{name}", kind, value))
    return found


def check_tax_ids(invoice: Invoice, lines: Sequence[LineItem], context: Context) -> Outcome:
    """Every GSTIN has a valid state code and checksum; every TRN is 15 digits (§6.3)."""
    found = _tax_ids(invoice)
    if not found:
        return SKIP
    problems = [
        Problem(path, message)
        for path, kind, value in found
        if (message := TAX_ID_CHECKS[kind](value)) is not None
    ]
    return _fail(*problems) if problems else PASS


Validator = Callable[[Invoice, Sequence[LineItem], Context], Outcome]

VALIDATORS: dict[str, Validator] = {
    "totals": check_totals,
    "line_sum": check_line_sum,
    "tax_rates": check_tax_rates,
    "date": check_date,
    "currency": check_currency,
    "tax_ids": check_tax_ids,
}


def validate_invoice(
    invoice: Invoice, lines: Sequence[LineItem], context: Context
) -> dict[str, Any]:
    """Run every validator; the result is what `invoices.validation` stores."""
    checks: dict[str, Status] = {}
    fields: dict[str, list[dict[str, str]]] = {}
    for name, validator in VALIDATORS.items():
        outcome = validator(invoice, lines, context)
        checks[name] = outcome.status
        for problem in outcome.problems:
            fields.setdefault(problem.field, []).append({"check": name, "message": problem.message})
    return {
        "version": VERSION,
        "passed": not any(status == "fail" for status in checks.values()),
        "checks": checks,
        "fields": fields,
    }

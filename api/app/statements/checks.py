"""Balance checks: is every row of a statement read right? (S-25.3, architecture §9.3)

A misread amount or balance must be caught and shown, never quietly saved. Three kinds of check:

- **Row check** (`check_rows`): each printed running balance equals the balance before it ± the
  row's amount. The first row starts from the opening balance (a card's previous balance). A row
  without a printed balance carries the worked-out one on. After each printed balance the next row
  starts from it, so one wrong amount fails only its own row. Rows printed newest first are
  checked from the bottom up.
- **Statement checks** (`check_statement`):
  - bank account: opening + credits - debits = closing
  - card: previous balance + purchases - payments/refunds + fees/interest = total due, as printed
    in the summary, and previous balance + the rows' charges - their credits = total due
  - the printed total debits and credits equal the rows' sums
- **Page checks** (`app.statements.merge.check_page`): each page's printed totals against its own
  rows, run again here so an edit can clear them.

A check with a value missing on either side isn't run. Any failure sends the document to
`needs_review` (`app.statements.review`).

On a bank account the balance is what is held: credits add to it. On a card it is what is owed:
charges add to it.

Pure functions: nothing here reads or writes the database.
"""

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Any

from app.extraction.statement_schema import CREDIT_CARD
from app.models.statement import Direction
from app.statements.merge import PageCheck, check_page_totals
from app.statements.models import PageTotals


class Check(StrEnum):
    OK = "ok"
    FAILED = "failed"
    NONE = "none"  # nothing to check against


@dataclass(frozen=True)
class CheckRow:
    """What the checks need of one transaction."""

    date: dt.date | None
    amount: Decimal
    direction: Direction
    balance: Decimal | None
    amount_page: int  # the page its amount is printed on


@dataclass(frozen=True)
class RowResult:
    check: Check
    expected: Decimal | None  # the balance worked out from the row before, when there is one


@dataclass(frozen=True)
class StatementCheck:
    name: str  # closing_balance, total_due, total_due_summary, total_debits, total_credits, page_N
    printed: Decimal | None  # None for a page check: its totals are kept in `statements.pages`
    expected: Decimal | None
    ok: bool

    def as_dict(self) -> dict[str, Any]:
        """As stored in `statements.checks`: amounts as strings."""
        return {
            "name": self.name,
            "printed": None if self.printed is None else f"{self.printed:.2f}",
            "expected": None if self.expected is None else f"{self.expected:.2f}",
            "ok": self.ok,
        }


@dataclass(frozen=True)
class Header:
    """The printed values the statement checks use."""

    account_type: str
    opening_balance: Decimal | None = None
    closing_balance: Decimal | None = None
    previous_balance: Decimal | None = None
    total_due: Decimal | None = None
    purchases: Decimal | None = None
    payments: Decimal | None = None
    fees_and_interest: Decimal | None = None
    total_debits: Decimal | None = None
    total_credits: Decimal | None = None


@dataclass(frozen=True)
class Results:
    rows: list[RowResult]
    statement: list[StatementCheck]  # every check that ran, failed or not
    pages: list[PageCheck]  # one per page, in page order

    @property
    def failed_rows(self) -> int:
        return sum(1 for r in self.rows if r.check == Check.FAILED)

    @property
    def failed_totals(self) -> int:
        return sum(1 for c in self.statement if not c.ok)

    @property
    def status(self) -> Check:
        if self.failed_rows or self.failed_totals:
            return Check.FAILED
        if self.statement or any(r.check == Check.OK for r in self.rows):
            return Check.OK
        return Check.NONE


def change(row: CheckRow, account_type: str) -> Decimal:
    """How the row moves the balance."""
    adds = Direction.DEBIT if account_type == CREDIT_CARD else Direction.CREDIT
    return row.amount if row.direction == adds else -row.amount


def newest_first(rows: Sequence[CheckRow]) -> bool:
    """True when the rows are printed latest date first."""
    dates = [r.date for r in rows if r.date is not None]
    return len(dates) > 1 and dates[0] > dates[-1]


def check_rows(
    rows: Sequence[CheckRow], account_type: str, start: Decimal | None
) -> list[RowResult]:
    """Each row's running balance against the one before it ± its amount; `start` is the balance
    before the first row (in time). Results are in the rows' order."""
    order = list(range(len(rows)))
    if newest_first(rows):
        order.reverse()
    results: list[RowResult | None] = [None] * len(rows)
    before = start
    for index in order:
        row = rows[index]
        if before is None:
            results[index] = RowResult(Check.NONE, None)
            before = row.balance
            continue
        expected = before + change(row, account_type)
        if row.balance is None:
            results[index] = RowResult(Check.NONE, expected)
            before = expected
            continue
        ok = row.balance == expected
        results[index] = RowResult(Check.OK if ok else Check.FAILED, expected)
        before = row.balance
    return [r for r in results if r is not None]


def _sums(rows: Sequence[CheckRow]) -> tuple[Decimal, Decimal]:
    debits = sum((r.amount for r in rows if r.direction == Direction.DEBIT), Decimal(0))
    credits = sum((r.amount for r in rows if r.direction == Direction.CREDIT), Decimal(0))
    return debits, credits


def check_statement(rows: Sequence[CheckRow], header: Header) -> list[StatementCheck]:
    """The statement's printed totals against its rows (and, for a card, its own summary)."""
    debits, credits = _sums(rows)
    checks: list[StatementCheck] = []

    def add(name: str, printed: Decimal | None, expected: Decimal) -> None:
        checks.append(StatementCheck(name, printed, expected, printed == expected))

    if header.account_type == CREDIT_CARD:
        previous = (
            header.previous_balance
            if header.previous_balance is not None
            else header.opening_balance
        )
        due = header.total_due if header.total_due is not None else header.closing_balance
        if previous is not None and due is not None:
            add("total_due", due, previous + debits - credits)
        if (
            previous is not None
            and due is not None
            and header.purchases is not None
            and header.payments is not None
        ):
            fees = header.fees_and_interest or Decimal(0)
            add("total_due_summary", due, previous + header.purchases - header.payments + fees)
    elif header.opening_balance is not None and header.closing_balance is not None:
        add("closing_balance", header.closing_balance, header.opening_balance + credits - debits)
    if header.total_debits is not None:
        add("total_debits", header.total_debits, debits)
    if header.total_credits is not None:
        add("total_credits", header.total_credits, credits)
    return checks


def opening_of(header: Header) -> Decimal | None:
    """The balance before the first row."""
    if header.account_type == CREDIT_CARD and header.previous_balance is not None:
        return header.previous_balance
    return header.opening_balance


def run_checks(rows: Sequence[CheckRow], header: Header, pages: Sequence[PageTotals]) -> Results:
    """Every check on a statement: its rows, its totals and each page's totals. A page whose
    printed totals disagree with its rows is a failed statement check too (`page_N`)."""
    row_results = check_rows(rows, header.account_type, opening_of(header))
    statement = check_statement(rows, header)
    page_results: list[PageCheck] = []
    for page_no, totals in enumerate(pages, 1):
        own = [r for r in rows if r.amount_page == page_no]
        debits, credits = _sums(own)
        result = check_page_totals(totals, debits, credits, header.account_type)
        page_results.append(result)
        if result == PageCheck.MISMATCH:
            statement.append(StatementCheck(f"page_{page_no}", None, None, ok=False))
    return Results(rows=row_results, statement=statement, pages=page_results)

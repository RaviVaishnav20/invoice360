"""Join a statement's pages and repair rows split across a page break (S-25.2, architecture §9.3).

Each page is read on its own (`app.statements.extract`), so a row the page break cut in two comes
back as two pieces: the first at the bottom of one page, the rest at the top of the next. The rows
of all pages are joined in page order, then:

- **Continuation:** a row with no date and no amount is the rest of the row before it. Its
  description is added to that row's, and a balance, reference, posting date, foreign amount or
  instalment number the earlier piece lacks is taken from it (a card often prints the original
  currency on the line under the row).
- **Split amount:** a row with no date but an amount, after a row with no amount, is also the rest
  of that row (the date was printed on one page, the amount on the next).
- **Repeated row:** a page's first row that is the same as the previous page's last row (date,
  description, amounts and a printed balance) is that row printed again, and is dropped. Two
  identical rows without a printed balance are kept: they may be two real payments.
- **Date fill-down:** a row with an amount but no date takes the date of the row before it (banks
  that print the date once per day).
- A row that still has no amount is not a transaction, and is dropped.

These rules hold inside a page too, so a wrapped description the model gave as its own row is
joined back.

The header is the first value any page prints, page 1 first. Each page's printed totals are
compared with its rows (`check_page`): the debit and credit sums, and brought forward ± the rows =
carried forward. The result is recorded per page; the balance checks of S-25.3 act on it.

A PDF can join several statements (a yearly download of twelve monthly ones, S-34.7).
`split_parts` cuts the pages where the printed period moves on, and each part is merged on its own,
so the rules above never cross from one statement into the next.

Pure functions: nothing here reads or writes the database.
"""

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any

from app.extraction.statement_schema import CREDIT_CARD
from app.models.statement import Direction
from app.statements.models import AccountFields, PageTotals, StatementPage, StatementRow

HEADER_FIELDS = (
    "bank",
    "account_last4",
    "account_type",
    "period_start",
    "period_end",
    "currency",
    "opening_balance",
    "closing_balance",
)


class PageCheck(StrEnum):
    OK = "ok"  # every total the page prints agrees with its rows
    MISMATCH = "mismatch"  # at least one doesn't
    NONE = "none"  # the page prints no totals


@dataclass
class Row:
    """One transaction as it is being joined. `page_no` is the page the row starts on;
    `amount_page` the page its amount is printed on (used for that page's totals)."""

    page_no: int
    date: dt.date | None
    post_date: dt.date | None
    description: str | None
    debit: Decimal | None
    credit: Decimal | None
    balance: Decimal | None
    reference: str | None
    amount_page: int
    # Foreign currency and instalment fields as printed with the row (S-25.6).
    foreign_amount: Decimal | None = None
    foreign_currency: str | None = None
    fx_rate: Decimal | None = None
    fx_fee: Decimal | None = None
    instalment_no: int | None = None
    instalments_total: int | None = None

    @classmethod
    def of(cls, row: StatementRow, page_no: int) -> "Row":
        return cls(
            page_no=page_no,
            date=row.date,
            post_date=row.posting_date,
            description=row.description,
            debit=row.debit,
            credit=row.credit,
            balance=row.balance,
            reference=row.reference,
            amount_page=page_no,
            foreign_amount=row.foreign_amount,
            foreign_currency=row.foreign_currency,
            fx_rate=row.fx_rate,
            fx_fee=row.fx_fee,
            instalment_no=row.instalment_no,
            instalments_total=row.instalments_total,
        )

    @property
    def has_amount(self) -> bool:
        return self.debit is not None or self.credit is not None

    @property
    def amount(self) -> Decimal:
        value = self.debit if self.debit is not None else self.credit
        if value is None:
            raise ValueError("row has no amount")
        return value

    @property
    def direction(self) -> Direction:
        return Direction.DEBIT if self.debit is not None else Direction.CREDIT

    def absorb(self, rest: StatementRow, page_no: int) -> None:
        """Take the rest of this row from `rest`, a later piece of it."""
        if rest.description:
            self.description = (
                f"{self.description} {rest.description}" if self.description else rest.description
            )
        if not self.has_amount and (rest.debit is not None or rest.credit is not None):
            self.debit, self.credit = rest.debit, rest.credit
            self.amount_page = page_no
        if self.balance is None:
            self.balance = rest.balance
        if self.reference is None:
            self.reference = rest.reference
        if self.post_date is None:
            self.post_date = rest.posting_date
        if self.foreign_amount is None and rest.foreign_amount is not None:
            self.foreign_amount, self.foreign_currency = rest.foreign_amount, rest.foreign_currency
            self.fx_rate = rest.fx_rate
        if self.fx_fee is None:
            self.fx_fee = rest.fx_fee
        if self.instalment_no is None and rest.instalment_no is not None:
            self.instalment_no, self.instalments_total = rest.instalment_no, rest.instalments_total

    def same_as(self, row: StatementRow) -> bool:
        return (
            self.balance is not None
            and row.balance == self.balance
            and row.date == self.date
            and row.description == self.description
            and row.debit == self.debit
            and row.credit == self.credit
        )


@dataclass
class PageSummary:
    page_no: int
    rows: int = 0  # transactions that start on this page
    repaired: int = 0  # pieces joined to a row before them
    repeated: int = 0  # rows dropped as a repeat of the previous page's last row
    dropped: int = 0  # rows with no amount, dropped
    dates_filled: int = 0  # rows that took the date of the row before
    totals: PageTotals = field(default_factory=PageTotals)
    check: PageCheck = PageCheck.NONE
    read_from: str = "image"  # text, image or text_then_image (S-34.24)

    def as_dict(self) -> dict[str, Any]:
        """Stored in `statements.pages`: counts, printed totals as strings, and the check."""
        return {
            "page_no": self.page_no,
            "rows": self.rows,
            "repaired": self.repaired,
            "repeated": self.repeated,
            "dropped": self.dropped,
            "dates_filled": self.dates_filled,
            "totals": self.totals.model_dump(mode="json"),
            "check": self.check.value,
            "read_from": self.read_from,
        }


@dataclass
class MergedStatement:
    header: dict[str, Any]  # HEADER_FIELDS, as Python values
    account_fields: AccountFields
    extras: dict[str, Any]
    rows: list[Row]
    pages: list[PageSummary]

    @property
    def repaired(self) -> int:
        return sum(p.repaired for p in self.pages)

    @property
    def dropped(self) -> int:
        return sum(p.dropped + p.repeated for p in self.pages)


def join_rows(
    pages: list[StatementPage], first_page: int = 1
) -> tuple[list[Row], list[PageSummary]]:
    """Every page's rows, joined and repaired, and what each page gave. The pages are numbered
    from `first_page`, their number in the document."""
    rows: list[Row] = []
    summaries = [
        PageSummary(page_no=n, totals=p.page_totals) for n, p in enumerate(pages, first_page)
    ]
    for page_no, page in enumerate(pages, first_page):
        summary = summaries[page_no - first_page]
        for index, piece in enumerate(page.transactions):
            previous = rows[-1] if rows else None
            has_amount = piece.debit is not None or piece.credit is not None
            if (
                previous is not None
                and piece.date is None
                and (not has_amount or not previous.has_amount)
            ):
                previous.absorb(piece, page_no)  # continuation, or the split amount
                summary.repaired += 1
                continue
            if index == 0 and previous is not None and previous.same_as(piece):
                summary.repeated += 1
                continue
            row = Row.of(piece, page_no)
            if row.date is None and row.has_amount and previous is not None:
                row.date = previous.date
                summary.dates_filled += 1
            rows.append(row)
    kept: list[Row] = []
    for row in rows:
        if row.has_amount:
            kept.append(row)
            summaries[row.page_no - first_page].rows += 1
        else:
            summaries[row.page_no - first_page].dropped += 1
    return kept, summaries


def check_page_totals(
    totals: PageTotals, debits: Decimal, credits: Decimal, account_type: str
) -> PageCheck:
    """A page's printed totals against the sums of the rows whose amount it prints."""
    if not totals.printed():
        return PageCheck.NONE
    agrees: list[bool] = []
    if totals.total_debits is not None:
        agrees.append(totals.total_debits == debits)
    if totals.total_credits is not None:
        agrees.append(totals.total_credits == credits)
    if totals.brought_forward is not None and totals.carried_forward is not None:
        # A card's balance is what is owed: charges add to it. An account's is what is held.
        change = debits - credits if account_type == CREDIT_CARD else credits - debits
        agrees.append(totals.brought_forward + change == totals.carried_forward)
    if not agrees:
        return PageCheck.NONE
    return PageCheck.OK if all(agrees) else PageCheck.MISMATCH


def check_page(summary: PageSummary, rows: list[Row], account_type: str) -> PageCheck:
    """Compare a page's printed totals with the rows whose amount it prints."""
    own = [r for r in rows if r.amount_page == summary.page_no]
    debits = sum((r.amount for r in own if r.direction == Direction.DEBIT), Decimal(0))
    credits = sum((r.amount for r in own if r.direction == Direction.CREDIT), Decimal(0))
    return check_page_totals(summary.totals, debits, credits, account_type)


def _first(values: list[Any]) -> Any:
    return next((v for v in values if v is not None and v != [] and v != {}), None)


def merge_header(
    pages: list[StatementPage],
) -> tuple[dict[str, Any], AccountFields, dict[str, Any]]:
    """The header, account-type fields and type extras: each the first value a page prints. Lists
    (such as instalment plans) are joined across pages, each item once."""
    header = {name: _first([getattr(p, name) for p in pages]) for name in HEADER_FIELDS}

    def combine(dicts: list[dict[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key in dict.fromkeys(k for d in dicts for k in d):
            values = [d.get(key) for d in dicts]
            lists = [v for v in values if isinstance(v, list)]
            if lists and all(isinstance(v, list) or v is None for v in values):
                joined: list[Any] = []
                for item in (item for v in lists for item in v):
                    if item not in joined:  # a list some banks print on every page
                        joined.append(item)
                out[key] = joined
            else:
                out[key] = _first(values)
        return out

    fields = combine([p.account_fields.model_dump(mode="json") for p in pages])
    extras = combine([p.extras for p in pages])
    return header, AccountFields.model_validate(fields), extras


def merge_pages(
    pages: list[StatementPage], account_type: str, first_page: int = 1
) -> MergedStatement:
    """A statement's pages, in page order, as one statement. `first_page` is the number of the
    first of them in the document (a later part of a joined PDF starts after page 1)."""
    rows, summaries = join_rows(pages, first_page)
    for summary in summaries:
        summary.check = check_page(summary, rows, account_type)
    header, fields, extras = merge_header(pages)
    return MergedStatement(
        header=header, account_fields=fields, extras=extras, rows=rows, pages=summaries
    )


# Statements joined in one PDF (S-34.7) ---------------------------------------------------------


@dataclass(frozen=True)
class Part:
    """One statement of a document: its pages, and the number of the first in the document."""

    first_page: int
    pages: list[StatementPage]


def _after(
    start: dt.date | None, end: dt.date | None, since: dt.date | None, until: dt.date | None
) -> bool:
    """True when the period start..end lies wholly outside since..until: it can't be the same
    statement. A period overlapping the current one (a misread date, or a page printing the year
    while another prints a month of it) is taken as the same statement."""
    if start is not None and until is not None and start > until:
        return True
    return end is not None and since is not None and end < since


def split_parts(pages: list[StatementPage]) -> list[Part]:
    """The statements in a document's pages, in page order.

    A page printing a period that doesn't overlap the current statement's starts the next
    statement; a page printing no period belongs to the statement before it. A document whose
    pages print one period (or none) is one part.
    """
    parts: list[Part] = []
    since: dt.date | None = None
    until: dt.date | None = None
    for page_no, page in enumerate(pages, 1):
        start, end = page.period_start, page.period_end
        if parts and _after(start, end, since, until):
            parts.append(Part(first_page=page_no, pages=[page]))
            since, until = start, end
            continue
        if not parts:
            parts.append(Part(first_page=page_no, pages=[]))
        parts[-1].pages.append(page)
        since = since or start
        until = until or end
    return parts

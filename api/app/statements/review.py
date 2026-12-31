"""Checking a saved statement, and fixing it on the review screen (S-25.3, architecture §9.3).

`check_saved` runs the balance checks (`app.statements.checks`) on a statement's saved rows and
stores the result: each row's `check` and `expected_balance`, the statement's `check_status` and
`checks`, and each page's `check` in `statements.pages`. `settle` then moves the document to
`needs_review` when any check failed, or `processed` when none did, and writes its note. A document
joining several statements (S-34.7) is `needs_review` when a check of any of them failed, and its
note counts the statements and names the months that don't add up.

The pipeline runs both right after saving the rows (`app.pipeline.statement`). On the review
screen the user fixes the totals (`apply_header_edit`) or one row (`apply_row_edit`); each value
that changed is written as a `statement_corrections` row, and the checks run again:

    closing_balance          a printed total
    rows.12.amount           one field of row 12 (amount, direction, date, description, balance)

A changed amount or date is converted to AED again, and a changed row is compared again with the
account's other statements (`app.statements.overlap`). A changed description names the row's
merchant again from the rules and the cache (`app.statements.merchants`, S-26.1); the router
queues the AI call for a text neither knows. A changed description or direction types the row
again, with its category and spend status (`app.statements.classify`, S-26.2), from the rules and
the cache; the AI call for the rest is queued the same way. Saving the same values twice writes
nothing. Values are document content: never log them, only field paths.

"Not a repeat" (`not_a_repeat`, S-36.4) keeps a row the overlap check took for a repeat of an
earlier statement's row: it counts again, and stays counted whenever the account is worked out
again.
"""

import datetime as dt
import logging
from decimal import Decimal
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.documents.states import transition
from app.models import (
    Account,
    Document,
    DocumentStatus,
    Statement,
    StatementCorrection,
    Transaction,
)
from app.models.statement import Direction
from app.statements.accounts import MatchedHow, account_label
from app.statements.checks import Check, CheckRow, Header, Results, run_checks
from app.statements.classify import classify_rows, forget_type
from app.statements.merchants import name_rows
from app.statements.models import PageTotals
from app.statements.save import convert_amount
from app.statements.special import refresh_accounts

log = logging.getLogger(__name__)

S = DocumentStatus

# A statement can be fixed once the pipeline has finished with it.
EDITABLE: frozenset[str] = frozenset({S.PROCESSED.value, S.NEEDS_REVIEW.value})

HEADER_FIELDS = (
    "opening_balance",
    "closing_balance",
    "previous_balance",
    "total_due",
    "purchases",
    "payments",
    "fees_and_interest",
    "total_debits",
    "total_credits",
)

Balance = Annotated[Decimal, Field(max_digits=14, decimal_places=2)]
Money = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]
Positive = Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=2)]

UNKNOWN_ACCOUNT = "Couldn't tell which account this statement is for."
NOT_READ = "Its transactions can't be read yet: there is no statement type for its country."


class NotARepeat(Exception):
    """The row doesn't repeat an earlier statement's row."""


class NotEditable(Exception):
    """The statement's document is being read again."""


def _blank_to_none(value: Any) -> Any:
    if isinstance(value, str) and not value.strip():
        return None
    return value


class HeaderEdit(BaseModel):
    """The statement's printed totals, as the review screen shows them: all of them."""

    model_config = ConfigDict(extra="forbid")

    opening_balance: Balance | None = None
    closing_balance: Balance | None = None
    previous_balance: Balance | None = None
    total_due: Balance | None = None
    purchases: Money | None = None
    payments: Money | None = None
    fees_and_interest: Money | None = None
    total_debits: Money | None = None
    total_credits: Money | None = None

    _blank = field_validator(*HEADER_FIELDS, mode="before")(_blank_to_none)


class RowEdit(BaseModel):
    """One row as the review screen shows it. Exactly one of debit and credit."""

    model_config = ConfigDict(extra="forbid")

    date: dt.date | None = None
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = (
        None
    )
    debit: Positive | None = None
    credit: Positive | None = None
    balance: Balance | None = None

    _blank = field_validator("date", "description", "debit", "credit", "balance", mode="before")(
        _blank_to_none
    )

    @model_validator(mode="after")
    def _one_direction(self) -> "RowEdit":
        if (self.debit is None) == (self.credit is None):
            raise ValueError("give a debit or a credit, not both")
        return self

    @property
    def amount(self) -> Decimal:
        value = self.debit if self.debit is not None else self.credit
        assert value is not None  # noqa: S101 - _one_direction
        return value

    @property
    def direction(self) -> Direction:
        return Direction.DEBIT if self.debit is not None else Direction.CREDIT


# Notes ------------------------------------------------------------------------------------------


def rows_read(count: int | None) -> str:
    if count is None:
        return NOT_READ
    return f"{count} transaction{'' if count == 1 else 's'} read."


def lead(how: MatchedHow, label: str | None) -> str:
    """The note's first sentence: which account the statement was matched to."""
    if how == MatchedHow.MATCHED and label:
        return f"Matched to {label}."
    if how == MatchedHow.ADDED and label:
        return f"Added {label} from this statement."
    return UNKNOWN_ACCOUNT


def note(how: MatchedHow, label: str | None, count: int | None) -> str:
    """What the user sees with the processed statement. `count` is None when the rows weren't
    read."""
    return f"{lead(how, label)} {rows_read(count)}"


def month_label(statement: Statement) -> str:
    """ "Mar 2025" for a statement's period (its end, else its start), else "statement 3"."""
    day = statement.period_end or statement.period_start
    return day.strftime("%b %Y") if day is not None else f"statement {statement.part_no}"


def joined(labels: list[str]) -> str:
    """ "Jan 2025", "Jan 2025 and Mar 2025", "Jan 2025, Mar 2025 and Jun 2025"."""
    return labels[0] if len(labels) == 1 else f"{', '.join(labels[:-1])} and {labels[-1]}"


def parts_note(db: Session, document: Document, parts: list[Statement]) -> str:
    """The note of a document joining several statements (S-34.7): "Matched to Card 1234. 12
    statements read, Jan 2025 - Dec 2025, 1,840 transactions. Mar 2025 doesn't add up."."""
    earlier: dict[str, Any] = (document.extraction or {}).get("statement") or {}
    how = MatchedHow(earlier.get("account_match", MatchedHow.UNKNOWN.value))
    account_id = parts[0].account_id
    account = db.get(Account, account_id) if account_id else None
    count = (
        db.scalar(
            select(func.count())
            .select_from(Transaction)
            .where(
                Transaction.user_id == document.user_id,
                Transaction.statement_id.in_([p.id for p in parts]),
            )
        )
        or 0
    )
    first, last = month_label(parts[0]), month_label(parts[-1])
    span = first if first == last else f"{first} - {last}"
    rows = f"{count:,} transaction{'' if count == 1 else 's'}"
    text = (
        f"{lead(how, account_label(account) if account else None)} "
        f"{len(parts)} statements read, {span}, {rows}."
    )
    failed = [month_label(p) for p in parts if p.check_status == Check.FAILED.value]
    if failed:
        verb = "doesn't" if len(failed) == 1 else "don't"
        text = f"{text} {joined(failed)} {verb} add up."
    return text


def checks_note(results: Results) -> str | None:
    """What failed, in one sentence; None when nothing did."""
    rows = results.failed_rows
    parts = [f"{rows} row{'' if rows == 1 else 's'}"] if rows else []
    if results.failed_totals:
        parts.append("the totals")
    if not parts:
        return None
    verb = "doesn't" if parts == ["1 row"] else "don't"
    sentence = " and ".join(parts)
    return f"{sentence[0].upper()}{sentence[1:]} {verb} add up."


def _page_numbers(value: Any) -> list[int]:
    return sorted(n for n in value if isinstance(n, int)) if isinstance(value, list) else []


def missing_pages(document: Document) -> tuple[list[int], list[int]]:
    """The statement's pages that couldn't be read and wait for the user, and those the user left
    out (S-34.31), from the document's last reading."""
    earlier: dict[str, Any] = (document.extraction or {}).get("statement") or {}
    read: dict[str, Any] = earlier.get("read") or {}
    return _page_numbers(read.get("pages_unread")), _page_numbers(read.get("pages_skipped"))


def pages_label(pages: list[int]) -> str:
    """ "Page 16", "Pages 3 and 16", "Pages 1, 3 and 16"."""
    if len(pages) == 1:
        return f"Page {pages[0]}"
    return f"Pages {joined([str(n) for n in pages])}"


def missing_note(document: Document) -> str | None:
    """What the note says about pages that couldn't be read (S-34.31); None when none."""
    unread, skipped = missing_pages(document)
    sentences = []
    if unread:
        sentences.append(f"{pages_label(unread)} couldn't be read by the AI model.")
    if skipped:
        sentences.append(f"{pages_label(skipped)} left out.")
    return " ".join(sentences) or None


def statement_note(db: Session, document: Document, statement: Statement, results: Results) -> str:
    earlier: dict[str, Any] = (document.extraction or {}).get("statement") or {}
    how = MatchedHow(earlier.get("account_match", MatchedHow.UNKNOWN.value))
    account = db.get(Account, statement.account_id) if statement.account_id else None
    count = len(results.rows)
    text = note(how, account_label(account) if account else None, count)
    failed = checks_note(results)
    return f"{text} {failed}" if failed else text


# Checks -----------------------------------------------------------------------------------------


def _header(statement: Statement) -> Header:
    return Header(
        account_type=statement.account_type,
        **{name: getattr(statement, name) for name in HEADER_FIELDS},
    )


def transactions_of(db: Session, statement: Statement) -> list[Transaction]:
    return list(
        db.scalars(
            select(Transaction)
            .where(
                Transaction.statement_id == statement.id,
                Transaction.user_id == statement.user_id,
            )
            .order_by(Transaction.row_no)
        )
    )


def check_saved(db: Session, statement: Statement) -> Results:
    """Run every check on `statement`'s saved rows and store the results."""
    rows = transactions_of(db, statement)
    pages = [PageTotals.model_validate(p.get("totals") or {}) for p in statement.pages]
    results = run_checks(
        [
            CheckRow(
                date=r.txn_date,
                amount=r.amount,
                direction=Direction(r.direction),
                balance=r.balance_after,
                amount_page=r.amount_page_no,
            )
            for r in rows
        ],
        _header(statement),
        pages,
    )
    for row, result in zip(rows, results.rows, strict=True):
        row.check = result.check.value
        row.expected_balance = result.expected
    statement.check_status = results.status.value
    statement.checks = [c.as_dict() for c in results.statement]
    statement.pages = [
        {**page, "check": check.value}
        for page, check in zip(statement.pages, results.pages, strict=True)
    ]
    db.flush()
    return results


def settle(
    db: Session,
    document: Document,
    statement: Statement,
    results: Results,
    event: dict[str, Any],
) -> None:
    """Move the document to `needs_review` when a check failed or a page couldn't be read
    (S-34.31), else `processed`, and write its note. `statement` is the one just checked; with
    several in the document (S-34.7), a check of any of them that failed counts, as stored on each
    (`check_status`)."""
    parts = parts_of(db, document)
    details: dict[str, Any] = {
        **event,
        "checks": results.status.value,
        "failed_rows": results.failed_rows,
        "failed_totals": results.failed_totals,
    }
    if len(parts) > 1:
        failed = sum(1 for p in parts if p.check_status == Check.FAILED.value)
        target = S.NEEDS_REVIEW if failed else S.PROCESSED
        document.rejection_reason = parts_note(db, document, parts)
        details |= {"parts": len(parts), "failed_parts": failed}
    else:
        target = S.NEEDS_REVIEW if results.status == Check.FAILED else S.PROCESSED
        document.rejection_reason = statement_note(db, document, statement, results)
    unread, _ = missing_pages(document)
    if unread:
        target = S.NEEDS_REVIEW
        details["pages_unread"] = unread
    pages = missing_note(document)
    if pages:
        document.rejection_reason = f"{document.rejection_reason} {pages}"
    if document.status != target.value:
        transition(db, document, target, details)
    db.flush()


def parts_of(db: Session, document: Document) -> list[Statement]:
    """The document's statements in page order: one, or several joined in one PDF (S-34.7)."""
    return list(
        db.scalars(
            select(Statement)
            .where(Statement.document_id == document.id, Statement.user_id == document.user_id)
            .order_by(Statement.part_no)
        )
    )


# Edits ------------------------------------------------------------------------------------------


def _json(value: Any) -> Any:
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    return value


def _same(old: Any, new: Any) -> bool:
    if isinstance(old, Decimal) and isinstance(new, Decimal):
        return old.compare(new) == 0
    return bool(old == new)


def _document(db: Session, statement: Statement) -> Document:
    document = db.scalars(
        select(Document).where(
            Document.id == statement.document_id, Document.user_id == statement.user_id
        )
    ).one()
    if document.status not in EDITABLE:
        raise NotEditable(document.status)
    return document


def _correct(db: Session, statement: Statement, path: str, old: Any, new: Any) -> None:
    db.add(
        StatementCorrection(
            user_id=statement.user_id,
            statement_id=statement.id,
            field_path=path,
            old_value=_json(old),
            new_value=_json(new),
        )
    )


def _recheck(db: Session, document: Document, statement: Statement, changed: list[str]) -> None:
    results = check_saved(db, statement)
    settle(db, document, statement, results, {"stage": "review", "fields": changed})
    log.info(
        "statement %s: %d value(s) corrected (%s); checks %s",
        statement.id,
        len(changed),
        ", ".join(changed) or "none",
        results.status.value,
    )


def apply_header_edit(db: Session, statement: Statement, edit: HeaderEdit) -> list[str]:
    """Save the totals form and run the checks again; returns the fields that changed. The
    caller commits. Raises `NotEditable`."""
    document = _document(db, statement)
    changed: list[str] = []
    for name in HEADER_FIELDS:
        old, new = getattr(statement, name), getattr(edit, name)
        if _same(old, new):
            continue
        _correct(db, statement, name, old, new)
        setattr(statement, name, new)
        changed.append(name)
    _recheck(db, document, statement, changed)
    return changed


def apply_row_edit(db: Session, statement: Statement, row: Transaction, edit: RowEdit) -> list[str]:
    """Save one row and run the checks again; returns the field paths that changed. The caller
    commits. Raises `NotEditable`."""
    document = _document(db, statement)
    values = {
        "date": (row.txn_date, edit.date, "txn_date"),
        "description": (row.description_raw, edit.description, "description_raw"),
        "amount": (row.amount, edit.amount, "amount"),
        "direction": (row.direction, edit.direction.value, "direction"),
        "balance": (row.balance_after, edit.balance, "balance_after"),
    }
    changed: list[str] = []
    for field, (old, new, column) in values.items():
        if _same(old, new):
            continue
        path = f"rows.{row.row_no}.{field}"
        _correct(db, statement, path, old, new)
        setattr(row, column, new)
        changed.append(path)
    if any(p.endswith((".amount", ".date")) for p in changed):
        fallback = statement.period_end or document.created_at.astimezone(dt.UTC).date()
        conversion = convert_amount(db, {}, row.amount, row.currency, row.txn_date or fallback)
        row.fx_rate, row.amount_aed = conversion.fx_rate, conversion.grand_total_aed
    db.flush()
    if any(p.endswith(".description") for p in changed):
        # From rules and the cache now; the router queues the AI call for a text they don't know.
        name_rows(db, statement.user_id, [row], use_ai=False)
        forget_type(row)
    if any(not p.endswith(".balance") for p in changed):  # may repeat or pair with a row
        refresh_accounts(db, statement.user_id, [statement.account_id])
    if any(p.endswith((".description", ".direction")) for p in changed):
        # Typed again from the rules and the cache, as merchants are; the AI in the background.
        classify_rows(db, statement.user_id, [row], use_ai=False)
    _recheck(db, document, statement, changed)
    return changed


def not_a_repeat(db: Session, statement: Statement, row: Transaction) -> None:
    """The user says `row` is a transaction of its own, not a repeat of an earlier statement's row:
    it counts, now and whenever the account is worked out again. The caller commits. Raises
    `NotARepeat` when the row isn't marked as a repeat."""
    if row.duplicate_of_id is None:
        raise NotARepeat(row.id)
    row.not_repeat = True
    db.flush()
    refresh_accounts(db, statement.user_id, [statement.account_id])
    log.info("statement row %s kept as not a repeat", row.id)

"""Transactions repeated across statements (S-25.5, architecture §9.3).

Two statements of one account can print the same transaction: the same month uploaded twice (a
PDF and its CSV export), or a Jan-Feb statement after a January one. The repeat stays on its own
statement, so that statement's balance checks and review screen still see every printed row, but
it is marked `duplicate_of_id` = the row it repeats, and nothing that adds up spend counts it.

`refresh_overlaps` works the whole account out again from scratch, so it gives the same answer
whichever statement was saved, read again, corrected or deleted last:

- statements are taken in upload order (`documents.seq`); the first one to print a transaction
  keeps it, and a later statement's row repeating it is the duplicate
- a row repeats an earlier one when both have the same direction and amount, share a date (the
  transaction or posting date of either), and either have the same reference, or (when one has
  no reference) descriptions at least `SIMILAR` alike once normalised
- rows with the same direction, amount and running balance are the same transaction even when the
  two statements word it differently (S-34.25); these pair before the rule above
- two rows that both print a posting date must have the same one, and two that both print a
  running balance must have the same one (S-36.4): two AED 50 tolls a day apart are two charges,
  even when one's transaction date is the other's posting date
- matching is one to one between two statements, and never inside one statement: two equal
  coffees on one day are two transactions, and a second copy of that day pairs with each once
- a row the user said is "Not a repeat" (`not_repeat`, S-36.4) is never marked; a later
  statement's row may still repeat it

Rows without an account are never compared. Descriptions are document content: never log them.
"""

import re
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Document, Statement, Transaction

SIMILAR = 0.8
BALANCE_DAYS = 4
BALANCE_DAYS_SAME_TEXT = 15
_NOT_WORD = re.compile(r"[^0-9A-Z]+")


def normalise(text: str | None) -> str:
    """Upper case, with every run of punctuation or spaces made one space."""
    return _NOT_WORD.sub(" ", (text or "").upper()).strip()


def similar(a: str | None, b: str | None) -> bool:
    """Two descriptions read as the same: alike enough, or one cut short from the other (an
    export often truncates what the PDF prints in full)."""
    x, y = normalise(a), normalise(b)
    if not x or not y:
        return x == y
    if x.replace(" ", "") == y.replace(" ", ""):
        return True
    shorter, longer = sorted((x, y), key=len)
    if len(shorter) >= 8 and longer.startswith(shorter):
        return True
    return SequenceMatcher(None, x, y).ratio() >= SIMILAR


def _dates(row: Transaction) -> set[object]:
    return {d for d in (row.txn_date, row.post_date) if d is not None}


def _differ(a: object, b: object) -> bool:
    """Both printed, and not the same."""
    return a is not None and b is not None and a != b


def ruled_out(later: Transaction, earlier: Transaction) -> bool:
    """Both rows print a posting date, or a running balance, and it differs: two transactions."""
    return _differ(later.post_date, earlier.post_date) or _differ(
        later.balance_after, earlier.balance_after
    )


def repeats(later: Transaction, earlier: Transaction) -> bool:
    """`later` prints the same transaction as `earlier` (amount and direction already equal)."""
    if ruled_out(later, earlier) or not _dates(later) & _dates(earlier):
        return False
    ref_a, ref_b = (normalise(r.reference).replace(" ", "") for r in (later, earlier))
    if ref_a and ref_b:
        return ref_a == ref_b
    return similar(later.description_raw, earlier.description_raw)


@dataclass
class _Pool:
    """The rows kept so far, by direction and amount."""

    rows: dict[tuple[str, Decimal], list[Transaction]] = field(
        default_factory=lambda: defaultdict(list)
    )

    def add(self, row: Transaction) -> None:
        self.rows[(row.direction, row.amount)].append(row)

    def candidates(self, row: Transaction) -> list[Transaction]:
        return self.rows.get((row.direction, row.amount), [])


def _days_apart(a: Transaction, b: Transaction) -> int | None:
    if a.txn_date is None or b.txn_date is None:
        return None
    return abs((a.txn_date - b.txn_date).days)


def same_balance(later: Transaction, earlier: Transaction) -> bool:
    """`later` left the account with the same balance as `earlier` (amount and direction already
    equal): the same transaction, whatever each statement calls it. A bank can date it a few days
    apart, and further apart only when the wording is the same."""
    if later.balance_after is None or later.balance_after != earlier.balance_after:
        return False
    if _differ(later.post_date, earlier.post_date):
        return False
    days = _days_apart(later, earlier)
    if days is None:
        return False
    if days <= BALANCE_DAYS:
        return True
    return days <= BALANCE_DAYS_SAME_TEXT and normalise(later.description_raw) == normalise(
        earlier.description_raw
    )


def mark_duplicates(statements: Iterable[list[Transaction]]) -> dict[uuid.UUID, uuid.UUID | None]:
    """For every row of `statements` (each in printed order, the statements in upload order), the
    id of the earlier row it repeats, or None. Rows with the same balance pair first, so two equal
    payments on one day each find their own. A row marked "Not a repeat" repeats nothing."""
    pool = _Pool()
    found: dict[uuid.UUID, uuid.UUID | None] = {}
    for rows in statements:
        used: set[uuid.UUID] = set()  # earlier rows already paired with a row of this statement
        matched: dict[uuid.UUID, uuid.UUID] = {}
        for same in (same_balance, repeats):
            for row in rows:
                if row.id in matched or row.not_repeat:
                    continue
                match = next(
                    (c for c in pool.candidates(row) if c.id not in used and same(row, c)), None
                )
                if match is not None:
                    matched[row.id] = match.id
                    used.add(match.id)
        for row in rows:
            found[row.id] = matched.get(row.id)
        for row in rows:  # only after the statement: never matched inside it
            if row.id not in matched:
                pool.add(row)
    return found


def refresh_overlaps(
    db: Session, user_id: uuid.UUID, account_ids: Iterable[uuid.UUID | None]
) -> int:
    """Work out which rows of each account repeat an earlier statement's, and store it. Returns how
    many rows are duplicates now. The caller commits."""
    total = 0
    for account_id in {a for a in account_ids if a is not None}:
        rows = db.execute(
            select(Transaction, Document.seq)
            .join(
                Statement,
                (Statement.id == Transaction.statement_id)
                & (Statement.user_id == Transaction.user_id),
            )
            .join(
                Document,
                (Document.id == Statement.document_id) & (Document.user_id == Statement.user_id),
            )
            .where(Transaction.user_id == user_id, Transaction.account_id == account_id)
            .order_by(Document.seq, Statement.created_at, Statement.part_no, Transaction.row_no)
            .execution_options(populate_existing=True)  # a deleted original nulled some links
        ).all()
        by_statement: dict[uuid.UUID, list[Transaction]] = {}
        for row, _seq in rows:
            by_statement.setdefault(row.statement_id, []).append(row)
        found = mark_duplicates(by_statement.values())
        for row, _seq in rows:
            if row.duplicate_of_id != found[row.id]:
                row.duplicate_of_id = found[row.id]
        total += sum(1 for v in found.values() if v is not None)
    db.flush()
    return total

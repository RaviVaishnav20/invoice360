"""Transfers between the user's own accounts and card bill payments (S-27.1, architecture §10.2).

Money moved from one of the user's accounts to another isn't spend. `refresh_pairs` finds each
such move as a pair of transactions and stores it in `transfer_pairs`:

- **Sides.** A debit in one of the user's bank accounts and a credit in another of their
  accounts: a bank account (`own_transfer`) or a credit card's "payment received"
  (`card_payment`).
- **Amount and timing.** The same amount in the same currency, dated the same or the next day
  (either side's transaction or posting date).
- **A signal.** Amount and date alone could be two unrelated payments, so at least one of: the
  description names the other account's last digits (`LAST_DIGITS`), it names the user
  (`NAME`: two words of their display name, a card member or account holder name), or either side
  is worded as a transfer or a card payment (`WORDING`: the S-26.2 rules type it so, or it was
  typed so before).
- **Which counterpart.** When a row has several, the candidate pairs are taken best first: the
  higher score (the sum of the signals' points) first; among equals, the earliest debit takes its
  closest free credit, so two transfers of the same amount a day apart both pair. A row is in one
  pair at most.

Rows that never pair: duplicates, reversals and instalments (S-25.5, S-25.6), rows without an
account, a date or a currency, and rows whose type says they are something else (salary,
interest, a fee, cash, an investment, a wallet top-up).

Both sides of a pair become the pair's kind (`txn_type_source` `pair`), lose any category and
are excluded from spend (`app.statements.spend`). A row that was typed by a pair and is no longer
in one (its counterpart was deleted or edited) is typed again from the rules; if the rules don't
know it, by the AI (in the call, when the caller allows it, otherwise in the background).

The pairs are worked out again from scratch over all the user's transactions each time, so
running it again on the same rows gives the same pairs and adds no rows. It runs whenever types
change (`app.statements.classify.classify_rows`) and whenever an account's rows or links change
(`app.statements.special.refresh_accounts`). Descriptions and names are document content and
personal data: never log them.
"""

import datetime as dt
import logging
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, event, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    Account,
    Statement,
    Transaction,
    TransferKind,
    TransferPair,
    TxnType,
    TxnTypeSource,
    User,
)
from app.models.statement import Direction
from app.statements import spend
from app.statements.classify import classify_rows, facts_of, load_prompt, type_by_rule
from app.statements.merchants import normalise

log = logging.getLogger(__name__)

BANK, CARD = "bank_account", "credit_card"
DEBIT, CREDIT = Direction.DEBIT.value, Direction.CREDIT.value
PAIR = TxnTypeSource.PAIR.value
MAX_DAYS = 1  # same or next day

# Signal points: the other account's digits are the strongest sign, the user's name next.
LAST_DIGITS = 4
NAME = 2
WORDING = 1

TRANSFER_TYPES = frozenset({TxnType.OWN_TRANSFER.value, TxnType.CARD_PAYMENT.value})
# Types a row may have and still be one side of a pair (None: not typed yet).
DEBIT_TYPES = TRANSFER_TYPES | {TxnType.SENT_TO_OTHERS.value, TxnType.PURCHASE.value}
CREDIT_TYPES = TRANSFER_TYPES | {TxnType.INCOME_OTHER.value, TxnType.REFUND.value}
NAME_WORD_MIN = 2  # name words shorter than this are ignored
NAME_WORDS_NEEDED = 2


@dataclass(frozen=True)
class Side:
    """One transaction that may be a side of a pair, with what pairing needs of it."""

    row: Transaction
    account_type: str
    last4: str | None  # its account's
    dates: frozenset[dt.date]
    wording: bool  # worded as a transfer or a card payment
    named: bool  # names the user
    order: tuple[Any, ...]  # a fixed order for ties


@dataclass(frozen=True)
class Candidate:
    debit: Side
    credit: Side
    kind: TransferKind
    score: int
    gap: int  # days between the sides


@dataclass
class Result:
    pairs: int = 0
    added: int = 0
    removed: int = 0
    retyped: int = 0


# --- signals -----------------------------------------------------------------------------------


def names_of(values: Iterable[str | None]) -> list[frozenset[str]]:
    """The user's names as sets of normalised words; a name needs two words to be told apart."""
    found: list[frozenset[str]] = []
    for value in values:
        words = frozenset(w for w in normalise(value or "").split() if len(w) >= NAME_WORD_MIN)
        if len(words) >= NAME_WORDS_NEEDED and words not in found:
            found.append(words)
    return found


def names_user(description: str | None, names: Sequence[frozenset[str]]) -> bool:
    """Two words of one of the user's names appear as whole words of the description."""
    words = set(normalise(description or "").split())
    return any(len(name & words) >= NAME_WORDS_NEEDED for name in names)


def shows_digits(description: str | None, last4: str | None) -> bool:
    """The description names an account ending in `last4`: "XXXX4821", "**4821", "A/C 4821" or a
    whole number ending in them, never digits inside a longer run."""
    if not description or not last4:
        return False
    pattern = rf"(?<![0-9])(?:[xX*•#]+|[0-9]{{4,15}})?{re.escape(last4)}(?![0-9])"
    return re.search(pattern, description) is not None


def _dates(row: Transaction) -> frozenset[dt.date]:
    return frozenset(d for d in (row.txn_date, row.post_date) if d is not None)


def _gap(a: Side, b: Side) -> int:
    return min(abs((x - y).days) for x in a.dates for y in b.dates)


def score(debit: Side, credit: Side) -> int:
    """The pair's signal points (0: no signal, never paired)."""
    points = 0
    if shows_digits(debit.row.description_raw, credit.last4) or shows_digits(
        credit.row.description_raw, debit.last4
    ):
        points += LAST_DIGITS
    if debit.named or credit.named:
        points += NAME
    points += WORDING * (debit.wording + credit.wording)
    return points


# --- finding the pairs -------------------------------------------------------------------------


def _eligible(row: Transaction) -> bool:
    if row.account_id is None or row.currency is None or not _dates(row):
        return False
    if row.duplicate_of_id is not None or row.reversal_of_id is not None:
        return False
    if row.txn_type_source == PAIR or row.txn_type is None:
        return True
    allowed = DEBIT_TYPES if row.direction == DEBIT else CREDIT_TYPES
    return row.txn_type in allowed


def candidates(debits: Sequence[Side], credits: Sequence[Side]) -> list[Candidate]:
    """Every possible pair with a signal, best first."""
    by_amount: dict[tuple[str | None, Decimal], list[Side]] = defaultdict(list)
    for credit in credits:
        by_amount[(credit.row.currency, credit.row.amount)].append(credit)
    found: list[Candidate] = []
    for debit in debits:
        if debit.account_type != BANK:
            continue
        for credit in by_amount.get((debit.row.currency, debit.row.amount), ()):
            if credit.row.account_id == debit.row.account_id:
                continue
            gap = _gap(debit, credit)
            if gap > MAX_DAYS:
                continue
            points = score(debit, credit)
            if points == 0:
                continue
            kind = (
                TransferKind.CARD_PAYMENT
                if credit.account_type == CARD
                else TransferKind.OWN_TRANSFER
            )
            found.append(Candidate(debit, credit, kind, points, gap))
    found.sort(key=lambda c: (-c.score, c.debit.order, c.gap, c.credit.order))
    return found


def choose(found: Sequence[Candidate]) -> list[Candidate]:
    """The best candidates first, each row in one pair at most."""
    taken: set[uuid.UUID] = set()
    chosen: list[Candidate] = []
    for candidate in found:
        ids = (candidate.debit.row.id, candidate.credit.row.id)
        if taken.intersection(ids):
            continue
        taken.update(ids)
        chosen.append(candidate)
    return chosen


def _sides(db: Session, user_id: uuid.UUID) -> tuple[list[Transaction], list[Side], list[Side]]:
    """All the user's rows, and those that may be a debit or a credit side."""
    result = db.execute(
        select(Transaction, Statement.account_type, Account.last4, Account.card_member)
        .join(
            Statement,
            (Statement.id == Transaction.statement_id) & (Statement.user_id == Transaction.user_id),
        )
        .outerjoin(
            Account,
            (Account.id == Transaction.account_id) & (Account.user_id == Transaction.user_id),
        )
        .where(Transaction.user_id == user_id)
    ).all()
    holders = db.scalars(
        select(Statement.account_fields["account_holder"].astext).where(
            Statement.user_id == user_id
        )
    ).all()
    display = db.scalar(select(User.display_name).where(User.id == user_id))
    names = names_of([display, *holders, *(member for _r, _t, _l, member in result)])
    rules = load_prompt(get_settings().schemas_path).types

    rows: list[Transaction] = []
    debits: list[Side] = []
    credits: list[Side] = []
    for row, account_type, last4, _member in result:
        rows.append(row)
        if not _eligible(row):
            continue
        by_rule = type_by_rule(facts_of(row, account_type), rules)
        side = Side(
            row=row,
            account_type=account_type,
            last4=last4,
            dates=_dates(row),
            wording=(by_rule is not None and by_rule.value in TRANSFER_TYPES)
            or (row.txn_type in TRANSFER_TYPES and row.txn_type_source != TxnTypeSource.RULE.value),
            named=names_user(row.description_raw, names),
            order=(min(_dates(row)), str(row.statement_id), row.row_no),
        )
        (debits if row.direction == DEBIT else credits).append(side)
    return rows, debits, credits


# --- storing them ------------------------------------------------------------------------------


def _queue_after_commit(db: Session, user_id: uuid.UUID, statement_ids: set[uuid.UUID]) -> None:
    """Ask the AI about rows the rules couldn't type again, once this work is committed."""

    def queue(_session: Session) -> None:
        from app.statements.tasks import queue_merchants  # the task imports this module

        for statement_id in sorted(statement_ids, key=str):
            queue_merchants(user_id, statement_id)

    event.listen(db, "after_commit", queue, once=True)


def refresh_pairs(db: Session, user_id: uuid.UUID, *, use_ai: bool = False) -> Result:
    """Work out the user's pairs again, store them, and type both sides. `use_ai`: a row no longer
    paired that the rules can't type is asked about now, not in the background. The caller
    commits."""
    result = Result()
    rows, debits, credits = _sides(db, user_id)
    chosen = choose(candidates(debits, credits))
    wanted = {(c.debit.row.id, c.credit.row.id): c.kind.value for c in chosen}
    result.pairs = len(wanted)

    existing = db.scalars(select(TransferPair).where(TransferPair.user_id == user_id)).all()
    kept: set[tuple[uuid.UUID, uuid.UUID]] = set()
    stale: list[uuid.UUID] = []
    for pair in existing:
        key = (pair.debit_txn_id, pair.credit_txn_id)
        if wanted.get(key) == pair.kind:
            kept.add(key)
        else:
            stale.append(pair.id)
    if stale:
        db.execute(delete(TransferPair).where(TransferPair.id.in_(stale)))
        db.flush()  # a row may move to a new pair: its old one goes first
    for key, kind in wanted.items():
        if key not in kept:
            db.add(
                TransferPair(user_id=user_id, debit_txn_id=key[0], credit_txn_id=key[1], kind=kind)
            )
    result.added, result.removed = len(wanted) - len(kept), len(stale)
    db.flush()

    kind_of = {row_id: kind for key, kind in wanted.items() for row_id in key}
    changed: list[Transaction] = []
    unpaired: list[Transaction] = []
    for row in rows:
        paired_as = kind_of.get(row.id)
        if paired_as is not None:
            if (row.txn_type, row.txn_type_source, row.category_id) != (paired_as, PAIR, None):
                row.txn_type, row.txn_type_source, row.category_id = paired_as, PAIR, None
                changed.append(row)
        elif row.txn_type_source == PAIR:
            row.txn_type, row.txn_type_source, row.category_id = None, None, None
            unpaired.append(row)
    db.flush()
    if changed:
        spend.apply(db, user_id, changed)
    if unpaired:
        classify_rows(db, user_id, unpaired, use_ai=use_ai, pair=False)
        untyped = {row.statement_id for row in unpaired if row.txn_type is None}
        if untyped and not use_ai:
            _queue_after_commit(db, user_id, untyped)
    result.retyped = len(unpaired)
    if result.added or result.removed:
        log.info(
            "transfers: user %s: %d pairs (%d added, %d removed, %d retyped)",
            user_id,
            result.pairs,
            result.added,
            result.removed,
            result.retyped,
        )
    return result

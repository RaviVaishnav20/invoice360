"""Transfers between the user's own accounts and card bill payments (S-27.1), in the same currency
or across currencies and through exchange houses (S-27.2), architecture §10.2.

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
- **A purchase** (S-36.5, REVIEW.md M4). A debit already typed as a purchase needs a signal on its
  own side too: it names the other account's last digits or the user, or it is worded as a
  transfer. With the signal only on the credit ("PAYMENT RECEIVED" on a card the next day), the
  debit stays a purchase and the user is asked whether it paid the card
  (`card_payment_questions`, one per debit and credit at most): **Yes** pairs the two rows, **No**
  keeps the purchase and never asks again. The answers are kept; open questions are worked out
  again with the pairs.
- **Which counterpart.** When a row has several, the candidate pairs are taken best first: the
  higher score (the sum of the signals' points) first; among equals, the earliest debit takes its
  closest free credit, so two transfers of the same amount a day apart both pair. A row is in one
  pair at most.

**Across currencies** (S-27.2), from the rows no same-currency pair took:

- **Cross-currency** (`cross_currency`): a debit in a bank account and a credit in another bank
  account in another currency. The credit is the debit at the reference rate of the debit's date
  (`app.fx.rates`), within `TRANSFER_FX_TOLERANCE` (4%) either way, dated the same day or up to
  `TRANSFER_FX_MAX_WORKING_DAYS` (3) working days (Monday to Friday) later. A signal is needed:
  the other account's last digits, the user's name, own-transfer wording, or (`REMITTANCE`) either
  side names an inward remittance, an exchange house or a remittance app
  (`schemas/transfers/v1/remittance.json`). A debit on a credit card pairs only when it names an
  exchange house or a remittance app, and so does a debit typed as a purchase.
- **Exchange house** (`exchange_house`): the debit names an exchange house (a card payment there),
  or is a cash withdrawal whose cash was taken to one: a cash withdrawal pairs only with a credit
  that names an exchange house, as nothing else ties the two together. Paired, it is no longer a
  cash withdrawal, so it never adds to the cash pool.
- **Cost** (`cost_aed`): the debit in AED less the credit in AED, both at the reference rate,
  never below zero. It counts as spend under "Bank and transfer fees" (the spend ledger, S-29.1);
  a fee the bank prints as a row of its own is already a fee row and isn't added again.
- Both sides become `own_transfer`. Without a reference rate for either currency on the debit's
  date there is no pair.

Rows that never pair: duplicates, reversals and instalments (S-25.5, S-25.6), rows without an
account, a date or a currency, and rows whose type says they are something else (salary,
interest, a fee, cash (other than to an exchange house), an investment, a wallet top-up).

Both sides of a pair become the pair's type (`TYPE_OF`, `txn_type_source` `pair`), lose any
category and are excluded from spend (`app.statements.spend`). A row that was typed by a pair and
is no longer in one (its counterpart was deleted or edited) is typed again from the rules; if the
rules don't know it, by the AI (in the call, when the caller allows it, otherwise in the
background).

A row the user typed ("Not mine" on a probable own transfer, `txn_type_source` `user`) never
pairs. After pairing, the debits that still look like a transfer to the user's own account become
probable own transfers (S-27.3, `app.statements.probable`): left out of spend, with a prompt to
add the other account.

The pairs are worked out again from scratch over all the user's transactions each time, so
running it again on the same rows gives the same pairs and adds no rows. It runs whenever types
change (`app.statements.classify.classify_rows`) and whenever an account's rows or links change
(`app.statements.special.refresh_accounts`), and ends by linking invoices to the transactions
that paid them again (S-28.1, `app.matching.engine`). Descriptions and names are document content
and personal data: never log them.
"""

import datetime as dt
import json
import logging
import re
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy import delete, event, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.fx.rates import NoRate, aed_value
from app.models import (
    Account,
    CardPaymentQuestion,
    QuestionStatus,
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
from app.statements.classify import (
    classify_rows,
    facts_of,
    load_prompt,
    lock_transactions,
    type_by_rule,
)
from app.statements.merchants import normalise
from app.statements.probable import Probable, is_probable, refresh_prompts

log = logging.getLogger(__name__)

BANK, CARD = "bank_account", "credit_card"
DEBIT, CREDIT = Direction.DEBIT.value, Direction.CREDIT.value
PAIR = TxnTypeSource.PAIR.value
USER = TxnTypeSource.USER.value
MAX_DAYS = 1  # same or next day
OPEN, YES, NO = (QuestionStatus.OPEN.value, QuestionStatus.YES.value, QuestionStatus.NO.value)

# Signal points: the other account's digits are the strongest sign, the user's name next.
LAST_DIGITS = 4
NAME = 2
WORDING = 1
REMITTANCE = 2  # an inward remittance, an exchange house or a remittance app (S-27.2)

TRANSFER_TYPES = frozenset({TxnType.OWN_TRANSFER.value, TxnType.CARD_PAYMENT.value})
# Types a row may have and still be one side of a pair (None: not typed yet).
DEBIT_TYPES = TRANSFER_TYPES | {TxnType.SENT_TO_OTHERS.value, TxnType.PURCHASE.value}
CREDIT_TYPES = TRANSFER_TYPES | {TxnType.INCOME_OTHER.value, TxnType.REFUND.value}
CASH = TxnType.CASH_WITHDRAWAL.value
PURCHASE = TxnType.PURCHASE.value
# Across currencies a cash withdrawal may be the debit too (taken to an exchange house).
CROSS_DEBIT_TYPES = DEBIT_TYPES | {CASH}
NAME_WORD_MIN = 2  # name words shorter than this are ignored
NAME_WORDS_NEEDED = 2
# The type both sides of a pair get.
TYPE_OF = {
    TransferKind.OWN_TRANSFER.value: TxnType.OWN_TRANSFER.value,
    TransferKind.CARD_PAYMENT.value: TxnType.CARD_PAYMENT.value,
    TransferKind.CROSS_CURRENCY.value: TxnType.OWN_TRANSFER.value,
    TransferKind.EXCHANGE_HOUSE.value: TxnType.OWN_TRANSFER.value,
}
REMITTANCE_FILE = Path("transfers") / "v1" / "remittance.json"
FILS = Decimal("0.01")
SATURDAY = 5  # `date.weekday()`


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
    same: bool = True  # its type lets it pair in the same currency
    cross: bool = False  # its type lets it pair across currencies (S-27.2)
    cash: bool = False  # a cash withdrawal
    house: bool = False  # names an exchange house
    remit: bool = False  # names an inward remittance or a remittance app
    purchase: bool = False  # a debit typed as a purchase: needs a signal of its own (S-36.5)

    @property
    def currency(self) -> str | None:
        return self.row.currency


@dataclass(frozen=True)
class Candidate:
    debit: Side
    credit: Side
    kind: TransferKind
    score: int
    gap: int  # days between the sides (working days across currencies)
    deviation: Decimal = Decimal(0)  # across currencies: how far the credit is from the expected
    cost: Decimal | None = None  # across currencies: what the move cost, in AED
    ask: bool = False  # a purchase with no signal of its own: asked about, never paired (S-36.5)

    @property
    def key(self) -> tuple[uuid.UUID, uuid.UUID]:
        return (self.debit.row.id, self.credit.row.id)


@dataclass
class Result:
    pairs: int = 0
    added: int = 0
    removed: int = 0
    retyped: int = 0
    probable: int = 0  # debits that look like a transfer to an account not in the app (S-27.3)
    questions: int = 0  # purchases that may have paid a card, waiting for the user (S-36.5)


# --- signals -----------------------------------------------------------------------------------


def names_of(values: Iterable[str | None]) -> list[frozenset[str]]:
    """The user's names as sets of normalised words; a name needs two words to be told apart."""
    found: list[frozenset[str]] = []
    for value in values:
        words = frozenset(w for w in normalise(value or "").split() if len(w) >= NAME_WORD_MIN)
        if len(words) >= NAME_WORDS_NEEDED and words not in found:
            found.append(words)
    return found


def own_names(
    db: Session, user_id: uuid.UUID, members: Iterable[str | None] = ()
) -> list[frozenset[str]]:
    """The user's names: their display name and the holders their statements print, with any card
    `members` given."""
    holders = db.scalars(
        select(Statement.account_fields["account_holder"].astext).where(
            Statement.user_id == user_id
        )
    ).all()
    display = db.scalar(select(User.display_name).where(User.id == user_id))
    return names_of([display, *holders, *members])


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


@dataclass(frozen=True)
class Remittance:
    """The cross-currency signals, each keyword as its normalised words."""

    remittance: tuple[tuple[str, ...], ...]
    exchange_houses: tuple[tuple[str, ...], ...]
    apps: tuple[tuple[str, ...], ...]


def _phrases(values: Iterable[str]) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(normalise(v).split()) for v in values if normalise(v))


@cache
def load_remittance(schemas_path: Path) -> Remittance:
    """`<schemas_path>/transfers/v1/remittance.json`."""
    path = schemas_path / REMITTANCE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Remittance(
            remittance=_phrases(data["remittance"]),
            exchange_houses=_phrases(data["exchange_houses"]),
            apps=_phrases(data["apps"]),
        )
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise RuntimeError(
            f"could not read {path} ({type(exc).__name__}); check SCHEMAS_PATH"
        ) from None


def mentions(description: str | None, phrases: Sequence[Sequence[str]]) -> bool:
    """One of `phrases` appears, its words in order, as whole words of the description."""
    words = normalise(description or "").split()
    for phrase in phrases:
        n = len(phrase)
        if any(tuple(words[i : i + n]) == tuple(phrase) for i in range(len(words) - n + 1)):
            return True
    return False


def working_days(start: dt.date, end: dt.date) -> int:
    """Working days (Monday to Friday) after `start` up to and including `end`; `end` ≥ `start`."""
    days = (end - start).days
    weeks, rest = divmod(days, 7)
    count = weeks * 5
    for n in range(1, rest + 1):
        if (start + dt.timedelta(days=n)).weekday() < SATURDAY:
            count += 1
    return count


def _working_gap(debit: "Side", credit: "Side") -> int | None:
    """The fewest working days from a date of the debit to a date of the credit on or after it;
    None when the credit is always earlier."""
    gaps = [working_days(d, c) for d in debit.dates for c in credit.dates if c >= d]
    return min(gaps) if gaps else None


def _dates(row: Transaction) -> frozenset[dt.date]:
    return frozenset(d for d in (row.txn_date, row.post_date) if d is not None)


def _gap(a: Side, b: Side) -> int:
    return min(abs((x - y).days) for x in a.dates for y in b.dates)


def debit_signal(debit: Side, credit: Side) -> bool:
    """The debit itself says it moved the user's money: it names the other account's last digits
    or the user, or it is worded as a transfer or a card payment."""
    return debit.wording or debit.named or shows_digits(debit.row.description_raw, credit.last4)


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
    if debit.currency != credit.currency and (
        debit.house or debit.remit or credit.house or credit.remit
    ):
        points += REMITTANCE
    return points


# --- finding the pairs -------------------------------------------------------------------------


def _eligible(row: Transaction) -> bool:
    """The row may be a side of some pair, whatever its type."""
    if row.account_id is None or row.currency is None or not _dates(row):
        return False
    return row.duplicate_of_id is None and row.reversal_of_id is None


def _type_allows(kind: str | None, direction: str, allowed_debit: frozenset[str]) -> bool:
    if kind is None:
        return True
    return kind in (allowed_debit if direction == DEBIT else CREDIT_TYPES)


def candidates(debits: Sequence[Side], credits: Sequence[Side]) -> list[Candidate]:
    """Every possible pair with a signal, best first. A purchase with no signal of its own is a
    candidate to ask about (`ask`), never to pair unasked."""
    by_amount: dict[tuple[str | None, Decimal], list[Side]] = defaultdict(list)
    for credit in credits:
        if credit.same:
            by_amount[(credit.row.currency, credit.row.amount)].append(credit)
    found: list[Candidate] = []
    for debit in debits:
        if debit.account_type != BANK or not debit.same:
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
            ask = debit.purchase and not debit_signal(debit, credit)
            found.append(Candidate(debit, credit, kind, points, gap, ask=ask))
    found.sort(key=lambda c: (-c.score, c.debit.order, c.gap, c.credit.order))
    return found


AedRate = Callable[[str, dt.date], Decimal | None]


def cross_candidates(
    debits: Sequence[Side],
    credits: Sequence[Side],
    aed: AedRate,
    *,
    tolerance: Decimal,
    max_days: int,
) -> list[Candidate]:
    """Every possible pair across currencies with a signal, best first (S-27.2). `aed` gives AED
    per 1 unit of a currency on a day, or None when there is no rate."""
    found: list[Candidate] = []
    for debit in debits:
        if not debit.cross:
            continue
        if debit.account_type != BANK and not (debit.house or debit.remit):
            continue  # a card pays a remittance only at an exchange house or a remittance app
        on = debit.row.txn_date or min(debit.dates)
        debit_aed = aed(debit.row.currency or "", on)
        if debit_aed is None:
            continue
        sent_aed = debit.row.amount * debit_aed
        for credit in credits:
            if (
                not credit.cross
                or credit.account_type != BANK
                or credit.row.currency == debit.row.currency
                or credit.row.account_id == debit.row.account_id
            ):
                continue
            if debit.cash and not credit.house:
                continue  # cash pairs only with money an exchange house sent
            gap = _working_gap(debit, credit)
            if gap is None or gap > max_days:
                continue
            credit_aed = aed(credit.row.currency or "", on)
            if credit_aed is None:
                continue
            with localcontext() as ctx:
                ctx.prec = 28
                expected = sent_aed / credit_aed
                deviation = abs(credit.row.amount - expected) / expected
                received_aed = credit.row.amount * credit_aed
            if deviation > tolerance:
                continue
            points = score(debit, credit)
            if points == 0:
                continue
            kind = (
                TransferKind.EXCHANGE_HOUSE
                if debit.house or debit.cash
                else TransferKind.CROSS_CURRENCY
            )
            cost = max(Decimal(0), sent_aed - received_aed).quantize(FILS, rounding=ROUND_HALF_UP)
            found.append(Candidate(debit, credit, kind, points, gap, deviation, cost))
    found.sort(key=lambda c: (-c.score, c.debit.order, c.gap, c.deviation, c.credit.order))
    return found


def choose(found: Sequence[Candidate], taken: Iterable[uuid.UUID] = ()) -> list[Candidate]:
    """The best candidates first, each row in one pair at most; rows in `taken` are already in
    one."""
    used: set[uuid.UUID] = set(taken)
    chosen: list[Candidate] = []
    for candidate in found:
        ids = (candidate.debit.row.id, candidate.credit.row.id)
        if used.intersection(ids):
            continue
        used.update(ids)
        chosen.append(candidate)
    return chosen


def _rates(db: Session) -> AedRate:
    """AED per 1 unit of a currency on a day, looked up once each; None without a rate."""
    known: dict[tuple[str, dt.date], Decimal | None] = {}

    def aed(currency: str, on: dt.date) -> Decimal | None:
        key = (currency, on)
        if key not in known:
            try:
                known[key] = aed_value(db, currency, on).aed
            except (NoRate, ValueError):
                known[key] = None
        return known[key]

    return aed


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
    names = own_names(db, user_id, (member for _r, _t, _l, member in result))
    settings = get_settings()
    rules = load_prompt(settings.schemas_path).types
    signals = load_remittance(settings.schemas_path)

    rows: list[Transaction] = []
    debits: list[Side] = []
    credits: list[Side] = []
    for row, account_type, last4, _member in result:
        rows.append(row)
        if not _eligible(row) or row.txn_type_source == USER:
            continue  # the user said what it is
        by_rule = type_by_rule(facts_of(row, account_type), rules)
        # A row a pair typed is judged by what the rules make of it (None: not typed yet).
        kind = (
            (by_rule.value if by_rule is not None else None)
            if row.txn_type_source == PAIR
            else row.txn_type
        )
        same = row.txn_type_source == PAIR or _type_allows(kind, row.direction, DEBIT_TYPES)
        house = mentions(row.description_raw, signals.exchange_houses)
        remit = mentions(row.description_raw, signals.remittance) or mentions(
            row.description_raw, signals.apps
        )
        # A purchase sends money abroad only at an exchange house or a remittance app.
        cross = _type_allows(kind, row.direction, CROSS_DEBIT_TYPES) and (
            kind != PURCHASE or row.direction != DEBIT or house or remit
        )
        if not (same or cross):
            continue
        side = Side(
            row=row,
            account_type=account_type,
            last4=last4,
            dates=_dates(row),
            wording=(by_rule is not None and by_rule.value in TRANSFER_TYPES)
            # Typed so by the AI; a type a pair gave never counts, or a pair would keep itself.
            or (row.txn_type in TRANSFER_TYPES and row.txn_type_source == TxnTypeSource.AI.value),
            named=names_user(row.description_raw, names),
            order=(min(_dates(row)), str(row.statement_id), row.row_no),
            same=same and kind != CASH,
            cross=cross,
            cash=kind == CASH,
            house=house,
            remit=remit,
            purchase=kind == PURCHASE and row.direction == DEBIT,
        )
        (debits if row.direction == DEBIT else credits).append(side)
    return rows, debits, credits


# --- storing them ------------------------------------------------------------------------------


def _store_questions(db: Session, user_id: uuid.UUID, asked: Sequence[Candidate]) -> int:
    """Keep the open questions in step with `asked`; answered ones stay as they are. Returns how
    many are open."""
    wanted = {c.key: c.kind.value for c in asked}
    for question in db.scalars(
        select(CardPaymentQuestion).where(
            CardPaymentQuestion.user_id == user_id, CardPaymentQuestion.status == OPEN
        )
    ):
        key = (question.debit_txn_id, question.credit_txn_id)
        if key in wanted:
            question.kind = wanted.pop(key)
        else:
            db.delete(question)
    db.flush()
    for (debit_id, credit_id), kind in wanted.items():
        db.add(
            CardPaymentQuestion(
                user_id=user_id,
                debit_txn_id=debit_id,
                credit_txn_id=credit_id,
                kind=kind,
                status=OPEN,
            )
        )
    db.flush()
    return len(asked)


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
    lock_transactions(db, user_id)
    result = Result()
    settings = get_settings()
    rows, debits, credits = _sides(db, user_id)
    found = candidates(debits, credits)
    answers = {
        (q.debit_txn_id, q.credit_txn_id): q.status
        for q in db.scalars(
            select(CardPaymentQuestion).where(
                CardPaymentQuestion.user_id == user_id, CardPaymentQuestion.status != OPEN
            )
        )
    }
    # A purchase the user said paid the card pairs first; one they said didn't never does.
    chosen = choose(
        [c for c in found if answers.get(c.key) == YES]
        + [c for c in found if not c.ask and answers.get(c.key) != NO]
    )
    taken = [row_id for c in chosen for row_id in c.key]
    chosen += choose(
        cross_candidates(
            debits,
            credits,
            _rates(db),
            tolerance=settings.transfer_fx_tolerance,
            max_days=settings.transfer_fx_max_working_days,
        ),
        taken,
    )
    wanted = {c.key: (c.kind.value, c.cost) for c in chosen}
    result.pairs = len(wanted)
    paired = {row_id for key in wanted for row_id in key}
    asked = choose([c for c in found if c.ask and c.key not in answers], paired)
    result.questions = _store_questions(db, user_id, asked)

    existing = db.scalars(select(TransferPair).where(TransferPair.user_id == user_id)).all()
    kept: set[tuple[uuid.UUID, uuid.UUID]] = set()
    stale: list[uuid.UUID] = []
    for pair in existing:
        key = (pair.debit_txn_id, pair.credit_txn_id)
        if key in wanted and wanted[key][0] == pair.kind:
            kept.add(key)
            if pair.cost_aed != wanted[key][1]:
                pair.cost_aed = wanted[key][1]  # a rate changed
        else:
            stale.append(pair.id)
    if stale:
        db.execute(delete(TransferPair).where(TransferPair.id.in_(stale)))
        db.flush()  # a row may move to a new pair: its old one goes first
    for key, (kind, cost) in wanted.items():
        if key not in kept:
            db.add(
                TransferPair(
                    user_id=user_id,
                    debit_txn_id=key[0],
                    credit_txn_id=key[1],
                    kind=kind,
                    cost_aed=cost,
                )
            )
    result.added, result.removed = len(wanted) - len(kept), len(stale)
    db.flush()

    kind_of = {row_id: TYPE_OF[kind] for key, (kind, _cost) in wanted.items() for row_id in key}
    changed: list[Transaction] = []
    unpaired: list[Transaction] = []
    for row in rows:
        paired_as = kind_of.get(row.id)
        if paired_as is not None:
            if (row.txn_type, row.txn_type_source, row.category_id) != (paired_as, PAIR, None):
                row.txn_type, row.txn_type_source, row.category_id = paired_as, PAIR, None
                row.category_source = None
                changed.append(row)
        elif row.txn_type_source == PAIR:
            row.txn_type, row.txn_type_source, row.category_id = None, None, None
            row.category_source = None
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
    probable = [
        Probable(side.row, side.last4)
        for side in debits
        if side.account_type == BANK
        and side.row.id not in kind_of
        and is_probable(side.row, named=side.named)
    ]
    result.probable = refresh_prompts(db, user_id, probable).prompts
    from app.matching.engine import refresh_links  # it reads invoices and the pipeline

    refresh_links(db, user_id)  # S-28.1: which rows paid which invoices, now types are settled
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

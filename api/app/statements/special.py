"""Card quirks that would inflate spend: instalments, reversals and foreign currency (S-25.6,
architecture §9.3, §10.1).

- **Instalment plans** (EMI, Easy Payment Plan): a purchase moved into a plan stays the spend, once.
  - an instalment is a debit the model read with an instalment number ("EPP 03/12"), or whose
    description says so: a plan word (EPP, IPP, EMI, instalment) with "n/N" or "n OF N". It becomes
    `txn_type` `instalment` and is linked (`instalment_of_id`) to the purchase it pays off: an
    earlier debit of the same account for the instalment times the plan's count (or the original
    amount the statement lists for a plan of that instalment), within `TOLERANCE`. A purchase whose
    description shares a word with the instalment's is preferred, then the latest one.
  - the credit some banks print when the plan is booked (it takes the purchase back off the card)
    is a credit with a plan word and no number. It is linked one to one to an earlier debit of
    exactly its amount, and is `instalment` too.
  - a linked instalment and a booking credit never count: the purchase does. An instalment whose
    purchase isn't found (the plan began before the first statement uploaded) counts as spend and
    is flagged, until the purchase turns up. A booking credit without its purchase never counts.
  - rows that name a fee, interest, a charge or tax are never instalments: a plan's interest and
    processing fee are a cost of their own.
- **Reversals:** a credit with reversal wording (REV, REVERSAL, CANCELLED, VOID, …), or the very
  same description as a charge, is paired one to one with a debit of the same account and amount
  dated up to `REVERSAL_DAYS` before it (`reversal_of_id`). The pair cancels out, so neither
  counts. Any other credit of the same amount is a refund, which S-26.2 makes negative spend.
  A charge that pays an invoice (a payment link that pays: `auto` or `user`) is never reversed:
  the invoice counts it, so its credit is a refund (REVIEW.md H6). Matching still considers a
  reversed charge, and when it links one, the account is worked out again (`unreverse_paying`).
- **Foreign currency:** the original amount, currency, rate and a fee printed with the row are
  kept as read (`app.statements.save`). A fee the bank prints on its own row right after the
  purchase (`fee_rows`) is also noted as the purchase's `fx_fee`; the fee row stays a transaction
  of its own, so the fee is never counted twice.

`refresh_accounts` works each account out again from scratch after the overlaps (S-25.5): rows
repeating an earlier statement's are never linked. It runs whenever a statement of the account is
saved, read again, corrected or deleted, and ends by working out each row's spend status again
(`app.statements.spend`, S-26.2). `counts` is the SQL condition for a row that adds up into
spend; the spend ledger (S-29.1) builds on it.

Descriptions are document content: never log them.
"""

import datetime as dt
import re
import uuid
from collections.abc import Iterable, Sequence, Set
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, and_, exists, not_, or_, select
from sqlalchemy.orm import Session, aliased

from app.loans.detect import detect_loans
from app.models import (
    Account,
    AccountType,
    Document,
    PaymentLink,
    Statement,
    Transaction,
    TxnType,
    TxnTypeSource,
)
from app.models.payment_link import LinkStatus
from app.models.statement import Direction
from app.statements import spend
from app.statements.classify import lock_transactions
from app.statements.overlap import normalise, refresh_overlaps
from app.statements.transfers import refresh_pairs

TOLERANCE = Decimal("1.00")  # instalment x count against the purchase: rounding of each instalment
REVERSAL_DAYS = 30
DEBIT, CREDIT = Direction.DEBIT.value, Direction.CREDIT.value
INSTALMENT = TxnType.INSTALMENT.value
RULE = TxnTypeSource.RULE.value

_PLAN = re.compile(
    r"\b(EPP|IPP|EMI|EMIS|EASY PAYMENT PLAN|INSTAL+MENTS?|INSTL|INST PLAN|SMART ?PAY)\b"
)
_NUMBER = re.compile(r"(?<![0-9])([0-9]{1,2}) ?(?:/|OF) ?([0-9]{1,3})(?![0-9])")
_COST = re.compile(r"\b(FEES?|INTEREST|INT|CHARGES?|CHRGS?|VAT|GST|TAX|PROCESSING|PROC)\b")
_REVERSAL = re.compile(
    r"\b(REV|REVERSAL|REVERSED|REVERSE|RVSL|REVRSL|CANCEL|CANCELLED|CANCELED|CANCELLATION|VOID)\b"
)
_FX_FEE = re.compile(
    r"\b(CROSS ?BORDER|FOREIGN|INTERNATIONAL|INTL|FX|CURRENCY|CONVERSION|MARK ?UP|DCC|OVERSEAS)\b"
)
_WORD = re.compile(r"[A-Z][A-Z0-9]{2,}")
# Words that say nothing about the merchant, left out when comparing an instalment with purchases.
_PLAN_WORDS = frozenset(
    {"EPP", "IPP", "EMI", "EMIS", "EASY", "PAYMENT", "PLAN", "INSTALMENT", "INSTALLMENT", "INSTL"}
    | {"INSTALMENTS", "INSTALLMENTS", "INST", "SMART", "SMARTPAY", "PAY", "BOOKING", "CONVERSION"}
    | {"CONVERTED", "POS", "PURCHASE", "CARD", "DUBAI", "ABU", "DHABI", "SHARJAH", "MUMBAI"}
)


def plan_numbers(description: str | None) -> tuple[int, int] | None:
    """The "n/N" of an instalment's description ("EPP 03/12 SHARAF DG" gives (3, 12)), or None
    when it names no plan or no number."""
    text = normalise(description)
    if not _PLAN.search(text) or _COST.search(text):
        return None
    for match in _NUMBER.finditer(description.upper() if description else ""):
        no, total = int(match.group(1)), int(match.group(2))
        if 1 <= no <= total and 2 <= total <= 120:
            return no, total
    return None


def is_plan_row(row: Transaction) -> bool:
    """A row that names an instalment plan, and no fee, interest, charge or tax."""
    text = normalise(row.description_raw)
    return bool(_PLAN.search(text)) and not _COST.search(text)


def is_instalment(row: Transaction) -> bool:
    """An instalment of a plan: a debit read with an instalment number, or that prints one."""
    if row.direction != DEBIT or _COST.search(normalise(row.description_raw)):
        return False
    return row.instalment_no is not None or plan_numbers(row.description_raw) is not None


def is_booking(row: Transaction) -> bool:
    """The credit that moves a purchase into a plan."""
    return row.direction == CREDIT and row.instalment_no is None and is_plan_row(row)


def is_reversal_wording(row: Transaction) -> bool:
    return bool(_REVERSAL.search(normalise(row.description_raw)))


def _words(text: str | None) -> set[str]:
    return set(_WORD.findall(normalise(text))) - _PLAN_WORDS


def _day(row: Transaction) -> dt.date | None:
    return row.txn_date or row.post_date


def _on_or_before(earlier: Transaction, later: Transaction, days: int | None = None) -> bool:
    a, b = _day(earlier), _day(later)
    if a is None or b is None:
        return True
    return a <= b and (days is None or (b - a).days <= days)


@dataclass(frozen=True)
class Links:
    """What a row is found to be. `instalment_no`/`instalments_total` as printed or parsed."""

    txn_type: str | None = None
    instalment_of_id: uuid.UUID | None = None
    reversal_of_id: uuid.UUID | None = None
    instalment_no: int | None = None
    instalments_total: int | None = None


def _plan_targets(row: Transaction, plans: Sequence[dict[str, Any]]) -> list[Decimal]:
    """The purchase amounts an instalment may pay off: instalment x count, and the original amount
    of any plan the statement lists with this instalment amount."""
    targets: list[Decimal] = []
    numbers = (
        (row.instalment_no, row.instalments_total)
        if row.instalment_no is not None and row.instalments_total is not None
        else plan_numbers(row.description_raw)
    )
    if numbers is not None:
        targets.append(row.amount * numbers[1])
    for plan in plans:
        try:
            each = Decimal(str(plan.get("instalment_amount")))
            original = Decimal(str(plan.get("original_amount")))
        except ArithmeticError:
            continue
        count = plan.get("instalments_total")
        if each == row.amount and (numbers is None or count in (None, numbers[1])):
            targets.append(original)
    return targets


def _best(row: Transaction, candidates: list[Transaction]) -> Transaction | None:
    """The purchase sharing a word with `row`'s description first, then the latest, then the
    first printed."""
    if not candidates:
        return None
    words = _words(row.description_raw)
    ordered = sorted(
        enumerate(candidates),
        key=lambda pair: (
            not (words & _words(pair[1].description_raw)),
            -(_day(pair[1]) or dt.date.min).toordinal(),
            pair[0],
        ),
    )
    return ordered[0][1]


def link_rows(
    rows: Sequence[Transaction],
    plans: Sequence[dict[str, Any]] = (),
    paying: Set[uuid.UUID] = frozenset(),
    *,
    card: bool = True,
) -> dict[uuid.UUID, Links]:
    """What each of an account's rows is, its statements in upload order and each in printed order.
    `plans` are the instalment plans its statements list (`account_fields.instalment_plans`).
    Rows repeating an earlier statement's (`duplicate_of_id`) are never linked. Charges in `paying`
    pay an invoice, so they are never reversed. Only a credit card (`card`) has instalment plans: on
    a bank account "EMI 03/36" is a loan payment and "IPP" an instant payment (S-34.25)."""
    found: dict[uuid.UUID, Links] = {}
    live = [r for r in rows if r.duplicate_of_id is None]
    for row in rows:
        numbers = (
            (row.instalment_no, row.instalments_total)
            if row.instalment_no is not None
            else plan_numbers(row.description_raw)
            if row.direction == DEBIT
            else None
        )
        kind = INSTALMENT if card and (is_instalment(row) or is_booking(row)) else None
        found[row.id] = Links(
            txn_type=kind,
            instalment_no=numbers[0] if kind and numbers else None,
            instalments_total=numbers[1] if kind and numbers else None,
        )

    plan_rows = {r.id for r in live if found[r.id].txn_type == INSTALMENT}
    purchases = [r for r in live if r.direction == DEBIT and r.id not in plan_rows]
    instalment_of: dict[uuid.UUID, uuid.UUID] = {}

    booked: set[uuid.UUID] = set()  # purchases a booking credit already took back
    for row in live:
        if row.id in plan_rows and row.direction == CREDIT:
            candidates = [
                p
                for p in purchases
                if p.amount == row.amount and p.id not in booked and _on_or_before(p, row)
            ]
            match = _best(row, candidates)
            if match is not None:
                instalment_of[row.id] = match.id
                booked.add(match.id)
    for row in live:
        if row.id in plan_rows and row.direction == DEBIT:
            targets = _plan_targets(row, plans)
            candidates = [
                p
                for p in purchases
                if _on_or_before(p, row) and any(abs(p.amount - t) <= TOLERANCE for t in targets)
            ]
            match = _best(row, candidates)
            if match is not None:
                instalment_of[row.id] = match.id

    linked = set(instalment_of.values())
    reversal_of: dict[uuid.UUID, uuid.UUID] = {}
    reversed_: set[uuid.UUID] = set()
    charges = [r for r in purchases if r.id not in linked and r.id not in paying]
    for row in live:
        if row.direction != CREDIT or row.id in plan_rows:
            continue
        worded = is_reversal_wording(row)
        same = normalise(row.description_raw)
        candidates = [
            c
            for c in charges
            if c.id not in reversed_
            and c.amount == row.amount
            and _on_or_before(c, row, REVERSAL_DAYS)
            and (worded or (same != "" and normalise(c.description_raw) == same))
        ]
        match = _best(row, candidates)
        if match is not None:
            reversal_of[row.id] = match.id
            reversed_.add(match.id)

    return {
        row_id: Links(
            txn_type=links.txn_type,
            instalment_of_id=instalment_of.get(row_id),
            reversal_of_id=reversal_of.get(row_id),
            instalment_no=links.instalment_no,
            instalments_total=links.instalments_total,
        )
        for row_id, links in found.items()
    }


def fee_rows(rows: Sequence[Any]) -> dict[int, int]:
    """Of a statement's rows in printed order (anything with `description`, `debit`,
    `foreign_amount` and `fx_fee`), the bank's own foreign-currency fee rows: {index of the fee
    row: index of the purchase it is for}. A fee row is a debit right after a foreign-currency
    purchase that has no fee printed with it, and names a fee and something foreign."""
    found: dict[int, int] = {}
    for index in range(1, len(rows)):
        row, before = rows[index], rows[index - 1]
        text = normalise(row.description)
        if (
            row.debit is not None
            and before.debit is not None
            and before.foreign_amount is not None
            and before.fx_fee is None
            and _COST.search(text)
            and _FX_FEE.search(text)
        ):
            found[index] = index - 1
    return found


def counts() -> ColumnElement[bool]:
    """SQL: the transaction adds up into spend (or reduces it, for a credit). Not a repeat of an
    earlier statement's row (S-25.5), not one side of a charge and its reversal, and not an
    instalment of a purchase that is counted, nor a plan's booking credit (S-25.6)."""
    reversal = aliased(Transaction)
    return and_(
        Transaction.duplicate_of_id.is_(None),
        Transaction.reversal_of_id.is_(None),
        not_(
            exists().where(
                reversal.reversal_of_id == Transaction.id,
                reversal.user_id == Transaction.user_id,
            )
        ),
        or_(
            Transaction.txn_type.is_(None),
            Transaction.txn_type != INSTALMENT,
            and_(Transaction.instalment_of_id.is_(None), Transaction.direction == DEBIT),
        ),
    )


def paying_ids(db: Session, user_id: uuid.UUID) -> set[uuid.UUID]:
    """The user's transactions that pay an invoice: a payment link `auto` or `user`."""
    return set(
        db.scalars(
            select(PaymentLink.txn_id).where(
                PaymentLink.user_id == user_id,
                PaymentLink.status.in_([LinkStatus.AUTO.value, LinkStatus.USER.value]),
            )
        )
    )


def unreverse_paying(db: Session, user_id: uuid.UUID) -> bool:
    """After the payment links changed: a charge that now pays an invoice but is still paired with
    a reversal gets its account worked out again, so it counts through its invoice and the credit
    becomes a refund. Returns whether any did: the new refunds can then be matched (S-36.5). The
    caller commits."""
    reversal = aliased(Transaction)
    accounts = set(
        db.scalars(
            select(Transaction.account_id)
            .join(
                reversal,
                (reversal.reversal_of_id == Transaction.id)
                & (reversal.user_id == Transaction.user_id),
            )
            .where(
                Transaction.user_id == user_id,
                Transaction.id.in_(paying_ids(db, user_id)),
            )
        )
    )
    if not accounts:
        return False
    refresh_special(db, user_id, accounts)
    spend.refresh(db, user_id, accounts)
    return True


def refresh_special(
    db: Session, user_id: uuid.UUID, account_ids: Iterable[uuid.UUID | None]
) -> None:
    """Work out each account's instalments and reversals again, and store them. Runs after the
    overlaps. The caller commits."""
    paying = paying_ids(db, user_id)
    for account_id in {a for a in account_ids if a is not None}:
        result = db.execute(
            select(Transaction, Statement.account_fields)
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
            .execution_options(populate_existing=True)  # a deleted row nulled some links
        ).all()
        rows = [row for row, _fields in result]
        plans: list[dict[str, Any]] = []
        for _row, fields in result:
            for plan in (fields or {}).get("instalment_plans") or []:
                if isinstance(plan, dict) and plan not in plans:
                    plans.append(plan)
        account_type = db.scalar(
            select(Account.type).where(Account.id == account_id, Account.user_id == user_id)
        )
        found = link_rows(
            rows, plans, paying, card=account_type in (None, AccountType.CREDIT_CARD.value)
        )
        for row in rows:
            links = found[row.id]
            if row.txn_type == INSTALMENT or links.txn_type == INSTALMENT:
                row.txn_type = links.txn_type
                # No longer an instalment (its description changed): S-26.2 types it again.
                row.txn_type_source = RULE if links.txn_type == INSTALMENT else None
            if links.txn_type == INSTALMENT and row.instalment_no is None:
                row.instalment_no = links.instalment_no
                row.instalments_total = links.instalments_total
            row.instalment_of_id = links.instalment_of_id
            row.reversal_of_id = links.reversal_of_id
    db.flush()


def refresh_accounts(
    db: Session, user_id: uuid.UUID, account_ids: Iterable[uuid.UUID | None]
) -> int:
    """Everything worked out across an account's statements, again: the overlaps (S-25.5), the
    instalments and reversals, each row's spend status (S-26.2), the user's transfer pairs
    across accounts (S-27.1), then their loans (S-34.19): a loan whose rows went with a deleted or
    re-read statement goes too (S-36.3). Returns how many rows are duplicates. The caller commits.

    Takes the user's transaction lock first: another statement of the account saved at the same
    time must commit before the overlaps are worked out, or neither sees the other's rows."""
    lock_transactions(db, user_id)
    ids = list(account_ids)
    duplicates = refresh_overlaps(db, user_id, ids)
    refresh_special(db, user_id, ids)
    spend.refresh(db, user_id, ids)
    refresh_pairs(db, user_id)
    detect_loans(db, user_id)
    return duplicates

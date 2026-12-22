"""The first spend status of each transaction (S-26.2, architecture §10.1).

`status_of` puts the §10.1 rules into effect for one row, from its type and direction and the
links S-25.5 and S-25.6 found:

| Row | Status |
|---|---|
| repeats an earlier statement's row | excluded: duplicate |
| one side of a charge and its reversal | excluded: reversal |
| type not known yet | null |
| instalment of a counted purchase, or a plan's booking credit | excluded: instalment |
| instalment whose purchase isn't found yet (a debit) | spend |
| own transfer, card payment, investment | excluded, with the type as the reason |
| salary, other income | income |
| interest | income when credited, spend (a bank fee) when charged |
| probably sent to an own account not in the app yet | excluded: probable own transfer |
| sent to a payee the user doesn't count as spend | excluded: payee |
| purchase, fee, cash withdrawal, wallet top-up, sent to others | spend; a credit is a refund |
| refund | refund |

Both sides of a pair of the user's own accounts (S-27.1, `app.statements.transfers`) are typed
as the pair's kind, so they are excluded here too. A probable own transfer (S-27.3) is a row with
a `transfer_prompts` row (`app.statements.probable`); a payee is found by `app.statements.payees`.
The
spend ledger (S-29.1) reads this status. `refresh` works it out again for whole accounts whenever
their links change (`app.statements.special.refresh_accounts`), and `apply` for any rows whose
type was just set (`app.statements.classify`).
"""

import uuid
from collections.abc import Iterable, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ExcludedReason, Payee, SpendStatus, Transaction, TransferPrompt, TxnType
from app.models.statement import Direction
from app.statements.payees import payee_of

CREDIT = Direction.CREDIT.value
INCOME_TYPES = frozenset({TxnType.SALARY.value, TxnType.INCOME_OTHER.value})
EXCLUDED_TYPES = {
    TxnType.OWN_TRANSFER.value: ExcludedReason.OWN_TRANSFER,
    TxnType.CARD_PAYMENT.value: ExcludedReason.CARD_PAYMENT,
    TxnType.INVESTMENT.value: ExcludedReason.INVESTMENT,
}

Status = tuple[SpendStatus | None, ExcludedReason | None]


def status_of(
    row: Transaction,
    *,
    reversed_: bool,
    probable: bool = False,
    payee: Payee | None = None,
) -> Status:
    """The row's spend status and, when excluded, why. `reversed_`: a later credit reverses it;
    `probable`: it looks like a transfer to the user's own account with no other side yet;
    `payee`: who it was sent to, when a payee finds it."""
    if row.duplicate_of_id is not None:
        return SpendStatus.EXCLUDED, ExcludedReason.DUPLICATE
    if row.reversal_of_id is not None or reversed_:
        return SpendStatus.EXCLUDED, ExcludedReason.REVERSAL
    kind, credit = row.txn_type, row.direction == CREDIT
    if kind is None:
        return None, None
    if probable:
        return SpendStatus.EXCLUDED, ExcludedReason.PROBABLE_OWN_TRANSFER
    if (
        kind == TxnType.SENT_TO_OTHERS.value
        and not credit
        and payee is not None
        and not payee.counts_as_spend
    ):
        return SpendStatus.EXCLUDED, ExcludedReason.PAYEE
    if kind == TxnType.INSTALMENT.value:
        if row.instalment_of_id is None and not credit:
            return SpendStatus.SPEND, None  # the purchase isn't found yet: flagged, counted
        return SpendStatus.EXCLUDED, ExcludedReason.INSTALMENT
    if kind in EXCLUDED_TYPES:
        return SpendStatus.EXCLUDED, EXCLUDED_TYPES[kind]
    if kind in INCOME_TYPES:
        return SpendStatus.INCOME, None
    if kind == TxnType.INTEREST.value:
        return (SpendStatus.INCOME if credit else SpendStatus.SPEND), None
    if kind == TxnType.REFUND.value or credit:
        return SpendStatus.REFUND, None
    return SpendStatus.SPEND, None


def _reversed_ids(db: Session, user_id: uuid.UUID, ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    wanted = list(ids)
    if not wanted:
        return set()
    return set(
        db.scalars(
            select(Transaction.reversal_of_id).where(
                Transaction.user_id == user_id, Transaction.reversal_of_id.in_(wanted)
            )
        )
    )


def _probable_ids(db: Session, user_id: uuid.UUID, ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    wanted = list(ids)
    if not wanted:
        return set()
    return set(
        db.scalars(
            select(TransferPrompt.txn_id).where(
                TransferPrompt.user_id == user_id, TransferPrompt.txn_id.in_(wanted)
            )
        )
    )


def apply(db: Session, user_id: uuid.UUID, rows: Sequence[Transaction]) -> None:
    """Set the spend status of `rows` (of `user_id`). The caller commits."""
    reversed_ids = _reversed_ids(db, user_id, (r.id for r in rows))
    probable_ids = _probable_ids(db, user_id, (r.id for r in rows))
    payees: Sequence[Payee] = ()
    if any(r.txn_type == TxnType.SENT_TO_OTHERS.value for r in rows):
        payees = db.scalars(select(Payee).where(Payee.user_id == user_id)).all()
    for row in rows:
        status, reason = status_of(
            row,
            reversed_=row.id in reversed_ids,
            probable=row.id in probable_ids,
            payee=payee_of(row, payees)
            if payees and row.txn_type == TxnType.SENT_TO_OTHERS.value
            else None,
        )
        row.spend_status = status.value if status is not None else None
        row.excluded_reason = reason.value if reason is not None else None
    db.flush()


def refresh(db: Session, user_id: uuid.UUID, account_ids: Iterable[uuid.UUID | None]) -> None:
    """Work out the spend status of every row of the accounts again. The caller commits."""
    ids = {a for a in account_ids if a is not None}
    if not ids:
        return
    rows = db.scalars(
        select(Transaction).where(Transaction.user_id == user_id, Transaction.account_id.in_(ids))
    ).all()
    apply(db, user_id, rows)

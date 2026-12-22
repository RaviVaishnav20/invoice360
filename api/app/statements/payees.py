"""Payees: the people and businesses the user sends money to (S-27.3, architecture §10.1).

Money sent to others (`sent_to_others`) counts as spend under "Transfers to others" by default.
A payee the user marks as not counting (`counts_as_spend` false) leaves their transfers out of
spend (`excluded_reason` `payee`, `app.statements.spend`). A payee finds a row by its pattern: a
UPI VPA (`name@bank`) is the row's VPA; any other pattern is a run of normalised words that
appears, whole and in order, in the row's merchant or description.

"Not mine" on a probable own transfer (`app.statements.probable`) adds the row's payee, if it
names one, as a friend who counts; the user can change that in Settings → Payees. Adding,
changing or deleting a payee works out the spend status of the user's money sent to others
again. Names, patterns and descriptions are personal data: never log them.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Payee, PayeeKind, Transaction, TxnType
from app.statements.merchants import normalise

MAX_PAYEES = 500
NAME_MAX = 100
PATTERN_MAX = 255

DUPLICATE = "You already have a payee with this name or pattern."
TOO_MANY = f"You can have at most {MAX_PAYEES} payees."
NO_PATTERN = "Enter a name or pattern with letters or numbers."


class PayeeError(Exception):
    """A request the user can fix; the message is safe to show."""


def pattern_of(value: str | None) -> str:
    """What finds a payee's rows: a VPA in lower case, otherwise the normalised words."""
    raw = " ".join((value or "").split())
    if "@" in raw and " " not in raw:
        return raw.lower()[:PATTERN_MAX]
    return normalise(raw)[:PATTERN_MAX]


def counts_by_default(kind: PayeeKind) -> bool:
    """Money sent to others counts as spend; money to the user's own account doesn't."""
    return kind != PayeeKind.OWN


def matches(row: Transaction, pattern: str) -> bool:
    if "@" in pattern:
        return (row.upi_vpa or "").lower() == pattern
    wanted = pattern.split()
    if not wanted:
        return False
    n = len(wanted)
    for text in (row.merchant, row.description_raw):
        words = normalise(text or "").split()
        if any(words[i : i + n] == wanted for i in range(len(words) - n + 1)):
            return True
    return False


def payee_of(row: Transaction, payees: Sequence[Payee]) -> Payee | None:
    """The payee `row` was sent to: a VPA match first, then the longest matching pattern."""
    found = [p for p in payees if matches(row, p.pattern)]
    found.sort(key=lambda p: ("@" not in p.pattern, -len(p.pattern), p.pattern))
    return found[0] if found else None


def list_payees(db: Session, user_id: uuid.UUID) -> list[Payee]:
    return list(
        db.scalars(
            select(Payee).where(Payee.user_id == user_id).order_by(Payee.name, Payee.pattern)
        )
    )


def refresh_spend(db: Session, user_id: uuid.UUID) -> None:
    """Work out the spend status of the user's money sent to others again. The caller commits."""
    from app.statements import spend  # it finds payees with this module

    rows = db.scalars(
        select(Transaction).where(
            Transaction.user_id == user_id,
            Transaction.txn_type == TxnType.SENT_TO_OTHERS.value,
        )
    ).all()
    spend.apply(db, user_id, rows)


@dataclass(frozen=True)
class PayeeFields:
    name: str
    pattern: str | None  # None or empty: from the name
    kind: PayeeKind
    counts_as_spend: bool | None  # None: the kind's default


def _checked(fields: PayeeFields) -> tuple[str, str, bool]:
    name = " ".join(fields.name.split())[:NAME_MAX]
    pattern = pattern_of(fields.pattern or name)
    if not name or not pattern:
        raise PayeeError(NO_PATTERN)
    counts = (
        fields.counts_as_spend
        if fields.counts_as_spend is not None
        else counts_by_default(fields.kind)
    )
    return name, pattern, counts


def _commit(db: Session, user_id: uuid.UUID, payee: Payee) -> Payee:
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        if "uq_payees_user_id_pattern" in str(exc.orig):
            raise PayeeError(DUPLICATE) from None
        raise
    refresh_spend(db, user_id)
    db.commit()
    db.refresh(payee)
    return payee


def create_payee(db: Session, user_id: uuid.UUID, fields: PayeeFields) -> Payee:
    """Add a payee for `user_id` and commit. `db` must be scoped to that user."""
    name, pattern, counts = _checked(fields)
    if len(list_payees(db, user_id)) >= MAX_PAYEES:
        raise PayeeError(TOO_MANY)
    payee = Payee(
        user_id=user_id,
        name=name,
        pattern=pattern,
        kind=fields.kind.value,
        counts_as_spend=counts,
    )
    db.add(payee)
    return _commit(db, user_id, payee)


def update_payee(db: Session, payee: Payee, fields: PayeeFields) -> Payee:
    """Replace the payee's fields and commit."""
    name, pattern, counts = _checked(fields)
    payee.name, payee.pattern, payee.kind, payee.counts_as_spend = (
        name,
        pattern,
        fields.kind.value,
        counts,
    )
    return _commit(db, payee.user_id, payee)


def delete_payee(db: Session, payee: Payee) -> None:
    """Delete the payee and commit: their transfers count again."""
    user_id = payee.user_id
    db.delete(payee)
    db.flush()
    refresh_spend(db, user_id)
    db.commit()


def payee_from_row(db: Session, user_id: uuid.UUID, row: Transaction) -> Payee | None:
    """The row's payee, added as a friend who counts when no payee finds it yet ("Not mine").
    None when the row names nobody. The caller commits."""
    payees = list_payees(db, user_id)
    if (found := payee_of(row, payees)) is not None:
        return found
    name = " ".join((row.merchant or "").split())[:NAME_MAX]
    pattern = pattern_of(row.upi_vpa) if row.upi_vpa else pattern_of(name)
    if not pattern or len(payees) >= MAX_PAYEES:
        return None
    payee = Payee(
        user_id=user_id,
        name=name or pattern,
        pattern=pattern,
        kind=PayeeKind.FRIEND.value,
        counts_as_spend=True,
    )
    db.add(payee)
    db.flush()
    return payee

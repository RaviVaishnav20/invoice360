"""What paid for an invoice (S-28.3, architecture §10.4): "Paid with <nickname> ••last4 on <date>".

`paid_with` reads, for a set of invoices, the transactions their paying links (`auto` and `user`)
point at: the account that paid and the day it was charged. An invoice paid two ways has two
entries, oldest first; one with no paying link has none. The invoice detail, its line items and
the Assets tab show them.

The admin never sees accounts or transactions (§13): during "view as" only the payment type
(card, bank, wallet or cash) is shown, from `admin_spending_invoices.payment_type` (migration
0061). No admin view may read accounts or transactions, so the type of the account that paid is
stored on the invoice (`invoices.paid_by_type`) by `refresh_payment_types`, which the matching
engine runs after every change to the links, and account edits run when a type changes.

Read in the user's row-level-security scope. Account nicknames are the user's own data and are
never sent to the admin.
"""

import datetime as dt
import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from pydantic import BaseModel
from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session

from app.models import Account, Invoice, PaymentLink, Transaction
from app.models.account import CARD_TYPES, AccountType
from app.models.payment_link import PAYING
from app.statements.accounts import account_label


class PaidWith(BaseModel):
    account: str  # "Nickname ••4821", else "Emirates NBD credit card ••4821"
    on: dt.date | None  # the day it was charged (transaction date, else posting date)


def account_name(account: Account | None) -> str | None:
    """How payment screens name an account: its nickname with the last 4 digits when it has one,
    else the bank, type and last 4 ("Emirates NBD credit card ••4821")."""
    if account is None:
        return None
    if account.nickname:
        return f"{account.nickname} ••{account.last4}" if account.last4 else account.nickname
    return account_label(account)


@dataclass(frozen=True)
class _Paid:
    invoice_id: uuid.UUID
    account: Account | None
    on: dt.date | None


def _paid(db: Session, user_id: uuid.UUID, invoice_ids: Iterable[uuid.UUID]) -> list[_Paid]:
    ids = set(invoice_ids)
    if not ids:
        return []
    day = func.coalesce(Transaction.txn_date, Transaction.post_date)
    rows = db.execute(
        select(PaymentLink.invoice_id, Account, day)
        .join(
            Transaction,
            and_(Transaction.id == PaymentLink.txn_id, Transaction.user_id == PaymentLink.user_id),
        )
        .outerjoin(
            Account,
            and_(Account.id == Transaction.account_id, Account.user_id == Transaction.user_id),
        )
        .where(
            PaymentLink.user_id == user_id,
            PaymentLink.invoice_id.in_(ids),
            PaymentLink.status.in_(PAYING),
        )
        .order_by(PaymentLink.invoice_id, day, Transaction.id)
    ).all()
    return [_Paid(invoice_id, account, on) for invoice_id, account, on in rows]


def paid_with(
    db: Session, user_id: uuid.UUID, invoice_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, list[PaidWith]]:
    """Each invoice's payments, oldest first. Invoices without one are left out. A transaction
    with no account (a statement whose account was never chosen) is left out too: there is
    nothing to name."""
    out: dict[uuid.UUID, list[PaidWith]] = {}
    for paid in _paid(db, user_id, invoice_ids):
        name = account_name(paid.account)
        if name is not None:
            out.setdefault(paid.invoice_id, []).append(PaidWith(account=name, on=paid.on))
    return out


def account_payment_type(account_type: str) -> str:
    """card, wallet or bank, by the type of the account that paid."""
    if account_type in CARD_TYPES:
        return "card"
    if account_type == AccountType.WALLET:
        return "wallet"
    return "bank"


def refresh_payment_types(db: Session, user_id: uuid.UUID) -> int:
    """Set every invoice's `paid_by_type` from its oldest paying link's account (else the account
    it was paid with, S-34.9), and clear it on invoices no longer paid that way. Only changed
    rows are written, so running it again changes nothing. The caller commits. Returns how many
    invoices changed."""
    wanted: dict[uuid.UUID, str] = {}
    for paid in _paid(db, user_id, _paid_invoice_ids(db, user_id)):
        if paid.account is not None and paid.invoice_id not in wanted:
            wanted[paid.invoice_id] = account_payment_type(paid.account.type)
    # With no paying link, the account the user said paid it (S-34.9).
    for invoice_id, account_type in db.execute(
        select(Invoice.id, Account.type)
        .join(
            Account,
            and_(Account.id == Invoice.paid_account_id, Account.user_id == Invoice.user_id),
        )
        .where(Invoice.user_id == user_id)
    ):
        wanted.setdefault(invoice_id, account_payment_type(account_type))
    rows = db.execute(
        select(Invoice.id, Invoice.paid_by_type).where(
            Invoice.user_id == user_id,
            Invoice.paid_by_type.is_not(None) | Invoice.id.in_(list(wanted)),
        )
    ).all()
    current = {invoice_id: now for invoice_id, now in rows}
    changed = 0
    for invoice_id, now in current.items():
        target = wanted.get(invoice_id)
        if now != target:
            db.execute(
                update(Invoice)
                .where(Invoice.id == invoice_id, Invoice.user_id == user_id)
                .values(paid_by_type=target)
            )
            changed += 1
    return changed


def _paid_invoice_ids(db: Session, user_id: uuid.UUID) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(PaymentLink.invoice_id)
            .where(PaymentLink.user_id == user_id, PaymentLink.status.in_(PAYING))
            .distinct()
        )
    )

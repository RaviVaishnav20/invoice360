"""Accounts and cards: add, edit, archive, restore (S-24.1, architecture §9.1).

Only the last 4 digits of a number are accepted. Anything with more digits, such as a whole card
number pasted by mistake, is refused before it reaches the database, and the refusal never repeats
it. Number values are never logged.

A wallet top-up to a wallet the user added as an account is an own transfer, not spend (S-27.4,
`app.statements.spend`), so adding, changing or archiving a wallet account works the user's
top-ups out again.
"""

import re
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import CARD_TYPES, Account, AccountStatus, AccountType
from app.statements import spend

MAX_ACCOUNTS = 50

FULL_NUMBER = "Enter only the last 4 digits, not the full number."
NOT_LAST4 = "Enter the last 4 digits."
LAST4_REQUIRED = "Enter the last 4 digits. Only wallets can leave it empty."
DUPLICATE = "You already have this account. Restore it if it's archived."
TOO_MANY = f"You can have at most {MAX_ACCOUNTS} accounts and cards."

_DIGITS = re.compile(r"\d")


class AccountError(Exception):
    """A request the user can fix; the message is safe to show (it never contains a number)."""


def clean_last4(value: str | None, account_type: AccountType) -> str | None:
    """`value` as exactly four digits, or None for a wallet without one. Spaces, dashes and mask
    characters (•, *, x) around the digits are dropped; more than four digits is refused."""
    raw = (value or "").strip()
    if not raw:
        if account_type == AccountType.WALLET:
            return None
        raise AccountError(LAST4_REQUIRED)
    digits = "".join(_DIGITS.findall(raw))
    if len(digits) > 4:
        raise AccountError(FULL_NUMBER)
    if len(digits) != 4 or re.fullmatch(r"[\s•·*xX\-]*\d{4}", raw) is None:
        raise AccountError(NOT_LAST4)
    return digits


@dataclass(frozen=True)
class AccountFields:
    bank: str
    country: str
    type: AccountType
    last4: str | None
    currency: str
    nickname: str | None
    card_member: str | None


def _checked(fields: AccountFields) -> AccountFields:
    last4 = clean_last4(fields.last4, fields.type)
    card_member = fields.card_member if fields.type in CARD_TYPES else None
    return AccountFields(
        bank=fields.bank,
        country=fields.country,
        type=fields.type,
        last4=last4,
        currency=fields.currency,
        nickname=fields.nickname,
        card_member=card_member,
    )


def list_accounts(db: Session, user_id: uuid.UUID) -> list[Account]:
    """Active accounts first, then archived; each by bank, type and last 4."""
    return list(
        db.scalars(
            select(Account)
            .where(Account.user_id == user_id)
            .order_by(
                Account.status == AccountStatus.ARCHIVED,
                Account.bank,
                Account.type,
                Account.last4,
                Account.id,
            )
        )
    )


def get_account(db: Session, user_id: uuid.UUID, account_id: uuid.UUID) -> Account | None:
    return db.scalar(select(Account).where(Account.id == account_id, Account.user_id == user_id))


def _commit(
    db: Session, account: Account, *, wallets_changed: bool, type_changed: bool = False
) -> Account:
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        if "uq_accounts_user_bank_type_last4" in str(exc.orig):
            raise AccountError(DUPLICATE) from None
        raise
    if wallets_changed:
        spend.refresh_wallet_topups(db, account.user_id)
    if type_changed:  # how its invoices were paid, as the admin sees it (S-28.3)
        from app.matching.paid_with import refresh_payment_types  # it imports this module

        refresh_payment_types(db, account.user_id)
    db.commit()
    db.refresh(account)
    return account


def create_account(db: Session, user_id: uuid.UUID, fields: AccountFields) -> Account:
    """Add an account for `user_id` and commit. `db` must be scoped to that user."""
    fields = _checked(fields)
    if len(list_accounts(db, user_id)) >= MAX_ACCOUNTS:
        raise AccountError(TOO_MANY)
    account = Account(
        user_id=user_id,
        bank=fields.bank,
        country=fields.country,
        type=fields.type.value,
        last4=fields.last4,
        currency=fields.currency,
        nickname=fields.nickname,
        card_member=fields.card_member,
        status=AccountStatus.ACTIVE.value,
    )
    db.add(account)
    return _commit(db, account, wallets_changed=fields.type == AccountType.WALLET)


def update_account(
    db: Session, account: Account, fields: AccountFields, status: AccountStatus
) -> Account:
    """Replace the account's fields and status, and commit."""
    fields = _checked(fields)
    wallets_changed = AccountType.WALLET in (fields.type, account.type)
    type_changed = fields.type != account.type
    if type_changed:
        # Statements will be read with a type made for the old kind of account (S-25.1).
        account.type_key = None
    account.bank = fields.bank
    account.country = fields.country
    account.type = fields.type.value
    account.last4 = fields.last4
    account.currency = fields.currency
    account.nickname = fields.nickname
    account.card_member = fields.card_member
    account.status = status.value
    return _commit(db, account, wallets_changed=wallets_changed, type_changed=type_changed)

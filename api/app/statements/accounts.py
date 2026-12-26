"""Matching a statement to the user's account, or adding it (S-25.1, architecture §9.1).

`match_account` looks among the user's own accounts (row-level security shows no others) for the
statement's last 4 digits at the same bank. Banks compare by their names and known short names
(`app.passwords.banks.same_bank`), so "ENBD" on an account matches "Emirates NBD" on a statement.
When several accounts fit, one of the statement's kind (a card for a card statement, any other
account for a bank statement) wins over one of another kind, and an active one over an archived
one.

An account merged into another (S-34.18) leaves an alias (`account_aliases`): a statement with
its bank and last 4 that matches none of the user's accounts goes to the account it was merged
into, so the merged account is never added again.

With no match, the account is added from the statement, and the user is notified so they can check
it. It is added only when the statement names the bank and the last 4 digits and its country is
known: otherwise the statement stays unmatched (`unknown`), and nothing is guessed. An account that
would go past the user's limit isn't added either. Two workers adding the same account at once
meet the unique index; the loser reads the row the winner added.

Only the last 4 digits are ever kept or logged, as everywhere.
"""

import enum
import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.accounts.service import MAX_ACCOUNTS
from app.extraction.statement_schema import CREDIT_CARD, statement_account_type
from app.models import CARD_TYPES, Account, AccountAlias, AccountStatus, AccountType
from app.notifications.service import notify
from app.passwords.banks import same_bank
from app.pipeline.save import CURRENCY_COUNTRIES
from app.statements.identify import StatementHeader

log = logging.getLogger(__name__)

# Settings → Accounts and cards.
ACCOUNTS_LINK = "/settings#accounts"
ADDED_TITLE = "New account added"

# The currency an added account gets when the statement doesn't print one.
COUNTRY_CURRENCIES = {country: currency for currency, country in CURRENCY_COUNTRIES.items()}

TYPE_LABELS = {
    AccountType.SAVINGS: "savings account",
    AccountType.CURRENT: "current account",
    AccountType.CREDIT_CARD: "credit card",
    AccountType.DEBIT_CARD: "debit card",
    AccountType.WALLET: "wallet",
}


class MatchedHow(enum.StrEnum):
    MATCHED = "matched"  # one of the user's accounts
    ADDED = "added"  # added from this statement
    UNKNOWN = "unknown"  # couldn't tell, or couldn't add


@dataclass(frozen=True)
class AccountMatch:
    account: Account | None
    how: MatchedHow


def account_label(account: Account) -> str:
    """How notes and notifications name an account: "Emirates NBD credit card ••4821"."""
    kind = TYPE_LABELS.get(AccountType(account.type), account.type)
    number = f" ••{account.last4}" if account.last4 else ""
    return f"{account.bank} {kind}{number}"


def default_account_type(doc_kind: str | None) -> AccountType:
    """The kind of account a statement is for when it doesn't say: a card statement is a credit
    card's, a bank statement a savings account's."""
    return AccountType.CREDIT_CARD if doc_kind == "card_statement" else AccountType.SAVINGS


def only_account_at(
    db: Session, user_id: uuid.UUID, bank: str | None, statement_type: str
) -> Account | None:
    """The user's one active account at `bank` of this statement type, or None when there are
    none or several. For a spreadsheet statement that doesn't show its account number (S-25.4)."""
    if bank is None:
        return None
    found = [
        a
        for a in db.scalars(
            select(Account).where(
                Account.user_id == user_id, Account.status == AccountStatus.ACTIVE.value
            )
        )
        if same_bank(a.bank, bank) and statement_account_type(a.type) == statement_type
    ]
    return found[0] if len(found) == 1 else None


def find_account(
    db: Session, user_id: uuid.UUID, header: StatementHeader, statement_type: str
) -> Account | None:
    """The user's account this statement is for, or None."""
    if header.last4 is None:
        return None
    candidates = list(
        db.scalars(
            select(Account)
            .where(Account.user_id == user_id, Account.last4 == header.last4)
            .order_by(Account.created_at, Account.id)
        )
    )
    if header.bank is not None:
        candidates = [a for a in candidates if same_bank(a.bank, header.bank)]
    elif len(candidates) != 1:
        return None  # no bank printed: only an unambiguous last 4 will do
    if not candidates:
        return _merged_into(db, user_id, header)
    candidates.sort(
        key=lambda a: (
            statement_account_type(a.type) != statement_type,
            a.status != AccountStatus.ACTIVE,
        )
    )
    return candidates[0]


def _merged_into(db: Session, user_id: uuid.UUID, header: StatementHeader) -> Account | None:
    """The account a merged account with this bank and last 4 went into (S-34.18), or None."""
    found = {
        account.id: account
        for alias, account in db.execute(
            select(AccountAlias, Account)
            .join(
                Account,
                (Account.id == AccountAlias.account_id) & (Account.user_id == AccountAlias.user_id),
            )
            .where(AccountAlias.user_id == user_id, AccountAlias.last4 == header.last4)
            .order_by(AccountAlias.created_at, AccountAlias.id)
        )
        if header.bank is None or same_bank(alias.bank, header.bank)
    }
    return next(iter(found.values())) if len(found) == 1 else None


def match_account(
    db: Session,
    user_id: uuid.UUID,
    header: StatementHeader,
    *,
    doc_kind: str | None,
    country: str | None,
) -> AccountMatch:
    """The statement's account: an existing one, one added now (and the user notified), or none.
    `db` must be scoped to `user_id`. Added rows are flushed, and saved with the caller's commit."""
    account_type = (
        AccountType(header.account_type)
        if header.account_type is not None
        else default_account_type(doc_kind)
    )
    statement_type = statement_account_type(account_type)
    found = find_account(db, user_id, header, statement_type)
    if found is not None:
        return AccountMatch(found, MatchedHow.MATCHED)
    added = _add_account(db, user_id, header, account_type, country)
    if added is None:
        return AccountMatch(None, MatchedHow.UNKNOWN)
    return added


def _add_account(
    db: Session,
    user_id: uuid.UUID,
    header: StatementHeader,
    account_type: AccountType,
    country: str | None,
) -> AccountMatch | None:
    if header.bank is None or header.last4 is None or country is None:
        log.info("statement account: not enough to add one (bank, last 4 or country missing)")
        return None
    currency = header.currency or COUNTRY_CURRENCIES.get(country)
    if currency is None:
        log.info("statement account: no currency for a %s account; not added", country)
        return None
    count = db.scalar(select(func.count()).select_from(Account).where(Account.user_id == user_id))
    if (count or 0) >= MAX_ACCOUNTS:
        log.info("statement account: the user has %d accounts already; not added", count)
        return None
    account = Account(
        user_id=user_id,
        bank=header.bank,
        country=country,
        type=account_type.value,
        last4=header.last4,
        currency=currency,
        card_member=header.card_member if account_type in CARD_TYPES else None,
        status=AccountStatus.ACTIVE.value,
    )
    try:
        with db.begin_nested():
            db.add(account)
            db.flush()
    except IntegrityError:
        # Added meanwhile by another worker (same bank spelling, type and last 4): use that one.
        existing = db.scalar(
            select(Account).where(
                Account.user_id == user_id,
                func.lower(Account.bank) == header.bank.lower(),
                Account.type == account_type.value,
                Account.last4 == header.last4,
            )
        )
        return AccountMatch(existing, MatchedHow.MATCHED) if existing is not None else None
    notify(
        db,
        user_id,
        ADDED_TITLE,
        body=f"{account_label(account)} was added from a statement. Check its details.",
        link=ACCOUNTS_LINK,
    )
    log.info(
        "statement account: added a %s account %s",
        "card" if statement_account_type(account_type) == CREDIT_CARD else "bank",
        account.id,
    )
    return AccountMatch(account, MatchedHow.ADDED)

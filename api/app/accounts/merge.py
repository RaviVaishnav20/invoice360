"""Merge one of the user's accounts into another (S-34.18, architecture §9.1).

Two accounts that are really one (the same current account read once as "saving" and once as
"Islamic saving") become one: everything that points at the merged account moves to the kept
one, in one transaction, and the merged account is deleted.

- **What moves.** Every row of every table with a foreign key to `accounts` (`MOVED`): statements,
  transactions, documents, invoices paid from it, transfer prompts, its saved password and its own
  aliases. A test reads the foreign keys from the database, so a new one that isn't moved fails it.
- **Saved passwords.** One per account: the kept account's stays; the merged one's moves only when
  the kept account has none, and is deleted otherwise.
- **Alias.** The merged account's bank, kind and last 4 are kept as an alias of the kept account
  (`account_aliases`), so a later statement of it goes to the kept account instead of adding the
  merged one again (`app.statements.accounts.find_account`).
- **Transfers between the two** become nothing: a move from an account to itself. Both sides of
  each pair between them are typed `own_transfer` as the user's choice (`txn_type_source` `user`),
  so they stay out of spend and income and never pair again. Then everything is worked out again
  for the kept account (`app.statements.special.refresh_accounts`): the overlaps between its
  statements (S-25.5, shown in coverage, never dropped), instalments and reversals, spend, the
  user's transfer pairs and the invoices' payment links.
- **Which accounts.** Both must be the user's (404 otherwise, as row-level security hides any
  other), in the same currency and of the same statement kind: a credit card into a credit card,
  any other account into any other. The kept account's own fields stay; rename it or change its
  type afterwards with the edit form.

Written in the audit log with the two account ids only (never names or numbers). Not offered while
an admin views as a user: account endpoints refuse during view-as (§13).
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import ColumnElement, delete, func, select, update
from sqlalchemy.orm import Session

from app import audit
from app.db import Base
from app.extraction.statement_schema import statement_account_type
from app.models import (
    Account,
    AccountAlias,
    AccountType,
    AuditAction,
    DocumentPassword,
    Transaction,
    TransferPair,
    TxnType,
    TxnTypeSource,
    User,
)
from app.statements import spend
from app.statements.classify import lock_transactions
from app.statements.special import refresh_accounts

SAME = "Pick another account to keep."
CURRENCY = "Both accounts must be in the same currency."
KIND = "A credit card can only be merged into another credit card."

# Every table with a foreign key to `accounts`, and its column. The passwords and aliases are moved
# on their own (one password per account; aliases are unique), the rest by one update each.
MOVED: dict[str, str] = {
    "statements": "account_id",
    "transactions": "account_id",
    "documents": "account_id",
    "invoices": "paid_account_id",
    "transfer_prompts": "account_id",
    "document_passwords": "account_id",
    "account_aliases": "account_id",
}
_BY_UPDATE = ("statements", "transactions", "documents", "invoices", "transfer_prompts")


class MergeError(Exception):
    """A merge the user can fix by picking another account; the message is safe to show."""


@dataclass(frozen=True)
class MergePreview:
    statements: int
    transactions: int
    invoices: int
    documents: int
    password_moves: bool  # the merged account's saved password goes to the kept one
    password_dropped: bool  # both have one: the merged account's is deleted
    transfers: int  # pairs between the two that become nothing


def check(merged: Account, kept: Account) -> None:
    """Refuse a merge of an account into itself, across currencies or between kinds."""
    if merged.id == kept.id:
        raise MergeError(SAME)
    if merged.currency != kept.currency:
        raise MergeError(CURRENCY)
    if statement_account_type(merged.type) != statement_account_type(kept.type):
        raise MergeError(KIND)


def _column(table_name: str) -> ColumnElement[uuid.UUID]:
    return Base.metadata.tables[table_name].c[MOVED[table_name]]


def _count(db: Session, table_name: str, account: Account) -> int:
    table = Base.metadata.tables[table_name]
    column = _column(table_name)
    return (
        db.scalar(
            select(func.count())
            .select_from(table)
            .where(column == account.id, table.c.user_id == account.user_id)
        )
        or 0
    )


def _password(db: Session, account: Account) -> DocumentPassword | None:
    return db.scalar(
        select(DocumentPassword).where(
            DocumentPassword.user_id == account.user_id, DocumentPassword.account_id == account.id
        )
    )


def _pairs_between(db: Session, merged: Account, kept: Account) -> list[TransferPair]:
    debit = Transaction.__table__.alias("debit")
    credit = Transaction.__table__.alias("credit")
    ids = (merged.id, kept.id)
    return list(
        db.scalars(
            select(TransferPair)
            .join(debit, debit.c.id == TransferPair.debit_txn_id)
            .join(credit, credit.c.id == TransferPair.credit_txn_id)
            .where(
                TransferPair.user_id == merged.user_id,
                debit.c.account_id.in_(ids),
                credit.c.account_id.in_(ids),
                debit.c.account_id != credit.c.account_id,
            )
        )
    )


def preview(db: Session, merged: Account, kept: Account) -> MergePreview:
    """What merging `merged` into `kept` would move. `db` must be scoped to their user."""
    check(merged, kept)
    merged_password = _password(db, merged) is not None
    kept_password = _password(db, kept) is not None
    return MergePreview(
        statements=_count(db, "statements", merged),
        transactions=_count(db, "transactions", merged),
        invoices=_count(db, "invoices", merged),
        documents=_count(db, "documents", merged),
        password_moves=merged_password and not kept_password,
        password_dropped=merged_password and kept_password,
        transfers=len(_pairs_between(db, merged, kept)),
    )


def _cancel_transfers(db: Session, merged: Account, kept: Account) -> None:
    """Both sides of each pair between the two: a move from the account to itself."""
    rows = [
        txn_id
        for pair in _pairs_between(db, merged, kept)
        for txn_id in (pair.debit_txn_id, pair.credit_txn_id)
    ]
    if rows:
        db.execute(
            update(Transaction)
            .where(Transaction.user_id == kept.user_id, Transaction.id.in_(rows))
            .values(
                txn_type=TxnType.OWN_TRANSFER.value,
                txn_type_source=TxnTypeSource.USER.value,
                category_id=None,
                category_source=None,
            )
            .execution_options(synchronize_session=False)
        )


def _move_password(db: Session, merged: Account, kept: Account) -> None:
    password = _password(db, merged)
    if password is None:
        return
    if _password(db, kept) is not None:
        db.delete(password)
    else:
        password.account_id = kept.id
    db.flush()


def _move_aliases(db: Session, merged: Account, kept: Account) -> None:
    """The merged account's aliases, and the merged account itself, become the kept one's."""
    wanted: dict[tuple[str, str, str], None] = {}
    for alias in db.scalars(
        select(AccountAlias).where(
            AccountAlias.user_id == merged.user_id, AccountAlias.account_id == merged.id
        )
    ):
        wanted[(alias.bank, alias.type, alias.last4)] = None
        db.delete(alias)
    if merged.last4 is not None:
        wanted[(merged.bank, merged.type, merged.last4)] = None
    db.flush()
    existing = {
        (a.bank.lower(), a.type, a.last4)
        for a in db.scalars(select(AccountAlias).where(AccountAlias.user_id == kept.user_id))
    }
    own = (kept.bank.lower(), kept.type, kept.last4)
    for bank, kind, last4 in wanted:
        key = (bank.lower(), kind, last4)
        if key == own or key in existing:
            continue
        existing.add(key)
        db.add(
            AccountAlias(
                user_id=kept.user_id, account_id=kept.id, bank=bank, type=kind, last4=last4
            )
        )
    db.flush()


def merge(db: Session, actor: User, merged: Account, kept: Account) -> Account:
    """Move everything of `merged` to `kept`, delete `merged`, work the kept account out again and
    commit. `db` must be scoped to the accounts' user (`actor`)."""
    check(merged, kept)
    user_id = kept.user_id
    lock_transactions(db, user_id)
    wallets = AccountType.WALLET in (merged.type, kept.type)
    types_differ = merged.type != kept.type
    merged_id = merged.id

    _cancel_transfers(db, merged, kept)
    _move_password(db, merged, kept)
    _move_aliases(db, merged, kept)
    for name in _BY_UPDATE:
        table = Base.metadata.tables[name]
        db.execute(
            update(table)
            .where(_column(name) == merged_id, table.c.user_id == user_id)
            .values({MOVED[name]: kept.id})
            .execution_options(synchronize_session=False)
        )
    db.execute(
        delete(Account)
        .where(Account.id == merged_id, Account.user_id == user_id)
        .execution_options(synchronize_session=False)
    )
    db.expire_all()  # the updates above went around the session

    refresh_accounts(db, user_id, [kept.id])
    if wallets:
        spend.refresh_wallet_topups(db, user_id)
    if types_differ:  # how its invoices were paid, as the admin sees it (S-28.3)
        from app.matching.paid_with import refresh_payment_types  # it imports app.accounts

        refresh_payment_types(db, user_id)
    audit.record(
        db,
        actor,
        AuditAction.ACCOUNT_MERGE,
        actor,
        {"merged_account_id": str(merged_id), "kept_account_id": str(kept.id)},
    )
    db.commit()
    db.refresh(kept)
    return kept

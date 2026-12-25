"""Probable own transfers and the add-account prompt (S-27.3, architecture §10.2).

A debit that looks like a transfer to the user's own account, but whose other side isn't in any
statement yet, is left out of spend until the user says what it is:

- **Which rows.** A debit in a bank account that no pair took (`app.statements.transfers`), typed
  `own_transfer` by the rules or the AI, or sent to others with the user's name in the
  description. A row the user typed ("Not mine") never is.
- **The prompt.** "Looks like a transfer to your own account (HDFC ••7788). Add it?" The bank and
  last 4 are read from the description: digits after a mask (`XXXX7788`) or after "A/C" or "TO"
  (the last 4 of a longer number), never the row's own account's; the bank by its name, a short
  name or an IFSC code (`app.passwords.banks.bank_in_text`), the user's own banks first. When the
  user already has that account, there is nothing to add: the row waits for its statement.
- **Yes** adds the account (a savings account in the bank's country and currency, which the user
  can change in Settings → Accounts). **Not mine** makes it `sent_to_others`, from the user
  (`txn_type_source` `user`, never typed again by the rules or the AI, and never paired), counted
  under "Transfers to others", and adds its payee (`app.statements.payees`).
- **Which account?** (S-34.8) names one of the user's own accounts when the description doesn't:
  the row waits for that account's statement, as after "Yes".
- **When the other side arrives**, the pairing that runs with every new statement takes the row,
  and its prompt goes: the pair's type and exclusion replace it.

`refresh_prompts` works the prompts out again from scratch after every pairing, so running it
again adds no rows. A new prompt notifies the user once, per statement. Descriptions are document
content: never log them; only the last 4 digits of a number are ever kept.
"""

import logging
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.accounts.service import AccountError, AccountFields, create_account
from app.categorise.service import load_tree
from app.db import scoped_user_id
from app.models import (
    Account,
    AccountType,
    PromptStatus,
    Transaction,
    TransferPrompt,
    TxnType,
    TxnTypeSource,
)
from app.notifications.service import notify
from app.passwords.banks import KNOWN_BANKS, bank_in_text, same_bank
from app.statements import spend
from app.statements.accounts import COUNTRY_CURRENCIES
from app.statements.classify import TO_OTHERS
from app.statements.payees import payee_from_row

log = logging.getLogger(__name__)

OWN = TxnType.OWN_TRANSFER.value
TO_OTHER = TxnType.SENT_TO_OTHERS.value
BY_MACHINE = frozenset({TxnTypeSource.RULE.value, TxnTypeSource.AI.value})
USER = TxnTypeSource.USER.value

NOTIFY_TITLE = "Transfers to check"

# "XXXX7788", "**7788", "•••• 7788"
_MASKED = re.compile(r"(?<![0-9A-Za-z])[xX*•#]{2,}\s?([0-9]{4})(?![0-9])")
# "A/C 10120017788", "TO 7788", "ACCOUNT NO. 1012-0017788": the last 4 of the number.
_AFTER_WORD = re.compile(
    r"(?<![A-Za-z])(?:A/?C|ACCT|ACCOUNT|TO)(?![A-Za-z])[\s:.#/-]*(?:NO\b\.?)?[\s:.#-]*"
    r"((?:[0-9][\s-]?){4,18})(?![0-9])",
    re.IGNORECASE,
)


class PromptError(Exception):
    """A request the user can fix; the message is safe to show."""


class NoSuchAccount(PromptError):
    """The account isn't one of the user's."""


NO_DETAILS = "The description doesn't say which account. Pick it, or add a new one."
UNKNOWN_BANK = "This bank isn't known yet. Pick the account, or add a new one."
SAME_ACCOUNT = "That's the account the money left. Pick the one it went to."
NOT_YOURS = "That account isn't in your accounts any more."


@dataclass(frozen=True)
class Hint:
    bank: str | None
    last4: str | None
    account_id: uuid.UUID | None


def last4_in(description: str | None, own_last4: str | None) -> str | None:
    """The other account's last 4 digits as the description names them, never the row's own."""
    if not description:
        return None
    found = [m.group(1) for m in _MASKED.finditer(description)]
    for m in _AFTER_WORD.finditer(description):
        digits = re.sub(r"[^0-9]", "", m.group(1))
        found.append(digits[-4:])
    for last4 in found:
        if last4 != own_last4:
            return last4
    return None


def hint_of(row: Transaction, own_last4: str | None, accounts: Sequence[Account]) -> Hint:
    """What the description says about the other account, and the user's account it is."""
    last4 = last4_in(row.description_raw, own_last4)
    own_banks = sorted({a.bank for a in accounts})
    bank = bank_in_text(row.description_raw, own_banks) or bank_in_text(
        row.description_raw, KNOWN_BANKS
    )
    account_id = None
    if last4 is not None:
        fits = [
            a
            for a in accounts
            if a.last4 == last4
            and a.id != row.account_id
            and (bank is None or same_bank(a.bank, bank))
        ]
        fits.sort(key=lambda a: (a.status != "active", str(a.id)))
        if fits:
            account_id, bank = fits[0].id, fits[0].bank
    return Hint(bank=bank, last4=last4, account_id=account_id)


def is_probable(row: Transaction, *, named: bool) -> bool:
    """A debit no pair took looks like a transfer to the user's own account."""
    if row.txn_type_source not in BY_MACHINE:
        return False
    return row.txn_type == OWN or (row.txn_type == TO_OTHER and named)


@dataclass(frozen=True)
class Probable:
    row: Transaction
    own_last4: str | None


@dataclass
class Result:
    prompts: int = 0
    added: int = 0
    removed: int = 0


def refresh_prompts(db: Session, user_id: uuid.UUID, probable: Sequence[Probable]) -> Result:
    """Store the prompts for `probable` (the rows `is_probable` and in no pair), drop every other,
    and set the spend status of the rows that gained or lost one. The caller commits."""
    result = Result(prompts=len(probable))
    accounts = db.scalars(select(Account).where(Account.user_id == user_id)).all()
    wanted = {p.row.id: (p.row, hint_of(p.row, p.own_last4, accounts)) for p in probable}
    existing = {
        p.txn_id: p
        for p in db.scalars(select(TransferPrompt).where(TransferPrompt.user_id == user_id))
    }
    gone = [p for txn_id, p in existing.items() if txn_id not in wanted]
    for stale in gone:
        db.delete(stale)
    new: list[Transaction] = []
    for txn_id, (row, hint) in wanted.items():
        prompt = existing.get(txn_id)
        if prompt is None:
            db.add(
                TransferPrompt(
                    user_id=user_id,
                    txn_id=txn_id,
                    bank=hint.bank,
                    last4=hint.last4,
                    account_id=hint.account_id,
                    status=PromptStatus.OPEN.value,
                )
            )
            new.append(row)
        elif prompt.status == PromptStatus.OPEN.value and (
            prompt.bank,
            prompt.last4,
            prompt.account_id,
        ) != (hint.bank, hint.last4, hint.account_id):
            prompt.bank, prompt.last4, prompt.account_id = hint.bank, hint.last4, hint.account_id
    db.flush()
    changed_ids = {p.txn_id for p in gone} | {r.id for r in new}
    if changed_ids:
        rows = db.scalars(
            select(Transaction).where(
                Transaction.user_id == user_id, Transaction.id.in_(changed_ids)
            )
        ).all()
        spend.apply(db, user_id, rows)
    _notify(db, user_id, new)
    result.added, result.removed = len(new), len(gone)
    if new or gone:
        log.info(
            "probable transfers: user %s: %d (%d added, %d removed)",
            user_id,
            result.prompts,
            result.added,
            result.removed,
        )
    return result


def _notify(db: Session, user_id: uuid.UUID, rows: Iterable[Transaction]) -> None:
    """One notification per statement with new prompts, when the session is the user's."""
    by_statement: dict[uuid.UUID, int] = defaultdict(int)
    for row in rows:
        by_statement[row.statement_id] += 1
    if not by_statement or scoped_user_id(db) != user_id:
        return
    for statement_id, count in sorted(by_statement.items(), key=lambda kv: str(kv[0])):
        body = (
            "A transfer looks like it went to your own account. Add the account, or mark it as "
            "not yours."
            if count == 1
            else f"{count} transfers look like they went to your own accounts. Add the accounts, "
            "or mark them as not yours."
        )
        notify(db, user_id, NOTIFY_TITLE, body=body, link=f"/statements/{statement_id}#transfers")


# --- the user's answers ------------------------------------------------------------------------


def prompt_of(db: Session, user_id: uuid.UUID, prompt_id: uuid.UUID) -> TransferPrompt | None:
    return db.scalar(
        select(TransferPrompt).where(
            TransferPrompt.id == prompt_id, TransferPrompt.user_id == user_id
        )
    )


def add_account(db: Session, user_id: uuid.UUID, prompt: TransferPrompt) -> Account:
    """ "Yes": add the account the description names and commit. The row stays a probable own
    own transfer until that account's statement brings the other side."""
    if prompt.account_id is not None:
        account = db.get(Account, prompt.account_id)
        if account is not None:
            return account
    if prompt.bank is None or prompt.last4 is None:
        raise PromptError(NO_DETAILS)
    country = next((c for b, c in KNOWN_BANKS.items() if same_bank(b, prompt.bank)), None)
    if country is None:
        # One of the user's own banks: where their account at it is.
        country = db.scalar(
            select(Account.country).where(Account.user_id == user_id, Account.bank == prompt.bank)
        )
    if country is None or country not in COUNTRY_CURRENCIES:
        raise PromptError(UNKNOWN_BANK)
    prompt_id = prompt.id
    try:
        account = create_account(
            db,
            user_id,
            AccountFields(
                bank=prompt.bank,
                country=country,
                type=AccountType.SAVINGS,
                last4=prompt.last4,
                currency=COUNTRY_CURRENCIES[country],
                nickname=None,
                card_member=None,
            ),
        )
    except AccountError as exc:
        raise PromptError(str(exc)) from None
    prompt = db.get_one(TransferPrompt, prompt_id)
    prompt.status, prompt.account_id = PromptStatus.ADDED.value, account.id
    db.commit()
    return account


def answer_with(
    db: Session, user_id: uuid.UUID, prompt: TransferPrompt, account_id: uuid.UUID
) -> Account:
    """ "Which account?" (S-34.8): the transfer went to `account_id`, one of the user's own
    accounts other than the row's. The row stays a probable own transfer until that account's
    statement brings the other side, and the refresh of the prompts keeps the answer. Commits."""
    account = db.scalar(select(Account).where(Account.id == account_id, Account.user_id == user_id))
    if account is None:
        raise NoSuchAccount(NOT_YOURS)
    row = db.get_one(Transaction, prompt.txn_id)
    if row.account_id == account.id:
        raise PromptError(SAME_ACCOUNT)
    prompt.status, prompt.account_id = PromptStatus.ADDED.value, account.id
    db.commit()
    return account


def not_mine(db: Session, user_id: uuid.UUID, prompt: TransferPrompt) -> Transaction:
    """ "Not mine": the row was sent to someone else. It counts under "Transfers to others" (or
    not, as its payee says), and its payee is added when it names one. Commits."""
    row = db.get_one(Transaction, prompt.txn_id)
    by_path = load_tree(db).by_path()
    row.txn_type, row.txn_type_source = TO_OTHER, USER
    row.category_id = by_path.get(tuple(p.casefold() for p in TO_OTHERS))
    row.category_source = None
    db.delete(prompt)
    db.flush()
    payee_from_row(db, user_id, row)
    spend.apply(db, user_id, [row])
    db.commit()
    return row

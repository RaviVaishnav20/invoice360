"""Warranty, return and contract reminders (S-20.3, S-21.4, architecture §11): the daily job.

For each user, over the items the Assets tab lists that are still owned:

- **warranty**: from `WARRANTY_DAYS` days before the warranty that ends last (standard or
  extended) ends, until the day it ends.
- **return**: from `RETURN_DAYS` days before the last day to return the item, until that day.

And over the user's processed contracts (S-21.4):

- **contract_end**: from `CONTRACT_DAYS` days before the minimum term ends, until the day it ends.
- **contract_notice**: from `NOTICE_DAYS` days before the last day to give notice (the end of the
  term minus the notice period), until that day; only for a contract that renews on its own.

And over the user's card and bank transactions (S-28.3, `app.matching.nudge`):

- **missing_invoice**: a large electronics or appliance charge with no invoice a week later, once
  per transaction.

And over the user's credit cards (S-29.2, `app.accounts.reminders`):

- **card_due**: from 3 days before the latest statement's payment due date, until that day, unless
  it is already paid; once per statement.

A reminder is sent on any day in its window, not only on the first, so a missed run or an invoice
uploaded late still gets one. `reminders_sent` makes it exactly one: its key names the invoice, the
line number (or the contract) and the date, so a changed date gets a new reminder. The user turns
each kind off in Settings (`users.notify_warranty_expiry`, `users.notify_return_window`,
`users.notify_contract_end` for both contract kinds, `users.notify_missing_invoice`,
`users.notify_card_due`).

Each user runs in their own session and transaction, scoped to them.
"""

import datetime as dt
import logging
import uuid
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.accounts import reminders as card_reminders
from app.assets.service import AssetRow, list_assets, today
from app.contracts.terms import notice_by
from app.db import get_sessionmaker, user_session
from app.matching import nudge
from app.models import Contract, Document, DocumentStatus, ReminderSent, User, UserStatus
from app.models.asset import AssetStatus
from app.notifications.service import notify

log = logging.getLogger(__name__)

WARRANTY_DAYS = 30
RETURN_DAYS = 2
CONTRACT_DAYS = 30
NOTICE_DAYS = 7
NOTIFICATION_TYPE = "reminder"
NUDGE_LINK = "/upload"
MAX_ITEM_LENGTH = 120


class ReminderKind(StrEnum):
    WARRANTY = "warranty"
    RETURN = "return"
    CONTRACT_END = "contract_end"
    CONTRACT_NOTICE = "contract_notice"


@dataclass(frozen=True)
class Due:
    kind: ReminderKind
    row: AssetRow
    on: dt.date  # the warranty's last day, or the last day to return

    @property
    def key(self) -> str:
        return f"{self.kind.value}:{self.row.invoice.id}:{self.row.line.line_no}:{self.on}"


@dataclass(frozen=True)
class ContractDue:
    kind: ReminderKind
    contract: Contract
    on: dt.date  # the end of the minimum term, or the last day to give notice

    @property
    def key(self) -> str:
        return f"{self.kind.value}:{self.contract.id}:{self.on}"


@dataclass(frozen=True)
class Preferences:
    warranty: bool = True
    returns: bool = True
    contracts: bool = True
    missing_invoice: bool = True
    card_due: bool = True


@dataclass
class RunResult:
    users: int = 0
    sent: int = 0


def _in_window(on: dt.date | None, days: int, day: dt.date) -> bool:
    return on is not None and on - dt.timedelta(days=days) <= day <= on


def _return_by(row: AssetRow) -> dt.date | None:
    return max((w.return_by for w in row.warranties if w.return_by), default=None)


def due(rows: list[AssetRow], prefs: Preferences, day: dt.date) -> list[Due]:
    """The reminders whose window includes `day`, before checking what was already sent."""
    out: list[Due] = []
    for row in rows:
        if row.status != AssetStatus.OWNED:
            continue
        covering = row.covering
        if prefs.warranty and covering and _in_window(covering.ends_on, WARRANTY_DAYS, day):
            out.append(Due(ReminderKind.WARRANTY, row, covering.ends_on))
        return_by = _return_by(row)
        if prefs.returns and return_by and _in_window(return_by, RETURN_DAYS, day):
            out.append(Due(ReminderKind.RETURN, row, return_by))
    return out


def _days(on: dt.date, day: dt.date) -> str:
    left = (on - day).days
    if left == 0:
        return "today"
    if left == 1:
        return "tomorrow"
    return f"in {left} days"


def _item(row: AssetRow) -> str:
    name = (row.line.description_raw or row.product or "").strip() or "An item"  # as the tab
    return name if len(name) <= MAX_ITEM_LENGTH else name[: MAX_ITEM_LENGTH - 1] + "…"


def _message(reminder: Due, day: dt.date) -> tuple[str, str]:
    item = _item(reminder.row)
    when = _days(reminder.on, day)
    date = f"{reminder.on.day} {reminder.on:%b %Y}"
    if reminder.kind == ReminderKind.WARRANTY:
        return f"Warranty ends {when}: {item}", f"The warranty ends on {date}."
    return f"Return window closes {when}: {item}", f"The last day to return it is {date}."


def contracts_due(contracts: list[Contract], day: dt.date) -> list[ContractDue]:
    """The contract reminders whose window includes `day`, before checking what was sent."""
    out: list[ContractDue] = []
    for contract in contracts:
        end = contract.end_date
        if end is not None and _in_window(end, CONTRACT_DAYS, day):
            out.append(ContractDue(ReminderKind.CONTRACT_END, contract, end))
        deadline = notice_by(contract.end_date, contract.notice_days, contract.auto_renews)
        if deadline is not None and _in_window(deadline, NOTICE_DAYS, day):
            out.append(ContractDue(ReminderKind.CONTRACT_NOTICE, contract, deadline))
    return out


def _contracts(db: Session, user_id: uuid.UUID) -> list[Contract]:
    return list(
        db.scalars(
            select(Contract)
            .join(
                Document,
                (Document.id == Contract.document_id) & (Document.user_id == Contract.user_id),
            )
            .where(Contract.user_id == user_id, Document.status == DocumentStatus.PROCESSED)
            .order_by(Contract.end_date, Contract.id)
        )
    )


def _contract_name(contract: Contract) -> str:
    name = " ".join(p for p in (contract.provider, contract.plan) if p).strip() or "A contract"
    return name if len(name) <= MAX_ITEM_LENGTH else name[: MAX_ITEM_LENGTH - 1] + "…"


def _contract_message(reminder: ContractDue, day: dt.date) -> tuple[str, str]:
    name = _contract_name(reminder.contract)
    when = _days(reminder.on, day)
    date = f"{reminder.on.day} {reminder.on:%b %Y}"
    if reminder.kind == ReminderKind.CONTRACT_END:
        return f"Contract ends {when}: {name}", f"The minimum term ends on {date}."
    return (
        f"Notice deadline {when}: {name}",
        f"It renews on its own. To stop it, give notice by {date}.",
    )


def _claim(db: Session, user_id: uuid.UUID, key: str, day: dt.date) -> bool:
    """Record a reminder as sent; False when it was sent before."""
    claimed = db.scalar(
        insert(ReminderSent)
        .values(user_id=user_id, key=key, sent_on=day)
        .on_conflict_do_nothing(constraint="uq_reminders_sent_user_id_key")
        .returning(ReminderSent.id)
    )
    return claimed is not None


def remind_user(db: Session, user_id: uuid.UUID, prefs: Preferences, day: dt.date) -> int:
    """Send the user's due reminders not sent before. `db` is scoped to the user; the caller
    commits. Returns how many were sent."""
    sent = 0
    if prefs.warranty or prefs.returns:
        for reminder in due(list_assets(db, user_id), prefs, day):
            if not _claim(db, user_id, reminder.key, day):
                continue  # sent before
            title, body = _message(reminder, day)
            notify(
                db,
                user_id,
                title,
                body=body,
                link=f"/assets/{reminder.row.line.id}",
                type=NOTIFICATION_TYPE,
            )
            sent += 1
    if prefs.contracts:
        for contract_reminder in contracts_due(_contracts(db, user_id), day):
            if not _claim(db, user_id, contract_reminder.key, day):
                continue
            title, body = _contract_message(contract_reminder, day)
            notify(
                db,
                user_id,
                title,
                body=body,
                link=f"/contracts/{contract_reminder.contract.id}",
                type=NOTIFICATION_TYPE,
            )
            sent += 1
    if prefs.missing_invoice:
        for missing in nudge.missing_invoices(db, user_id, day):
            if not _claim(db, user_id, missing.key, day):
                continue
            title, body = nudge.message(missing)
            notify(db, user_id, title, body=body, link=NUDGE_LINK, type=NOTIFICATION_TYPE)
            sent += 1
    if prefs.card_due:
        for card in card_reminders.card_payments_due(db, user_id, day):
            if not _claim(db, user_id, card.key, day):
                continue
            title, body = card_reminders.message(card, day)
            notify(db, user_id, title, body=body, link=card.link, type=NOTIFICATION_TYPE)
            sent += 1
    return sent


def remind_all(day: dt.date | None = None) -> RunResult:
    """Run `remind_user` for every active user, one transaction each."""
    day = day or today()
    with get_sessionmaker()() as db:
        users = db.execute(
            select(
                User.id,
                User.notify_warranty_expiry,
                User.notify_return_window,
                User.notify_contract_end,
                User.notify_missing_invoice,
                User.notify_card_due,
            )
            .where(User.status == UserStatus.ACTIVE)
            .order_by(User.created_at)
        ).all()
    out = RunResult(users=len(users))
    for user_id, warranty, returns, contracts, missing, card_due in users:
        prefs = Preferences(warranty, returns, contracts, missing, card_due)
        with user_session(user_id) as db:
            out.sent += remind_user(db, user_id, prefs, day)
            db.commit()
    log.info("reminders: %d user(s), %d sent", out.users, out.sent)
    return out

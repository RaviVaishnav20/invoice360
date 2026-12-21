"""Warranty and return reminders (S-20.3, architecture §11): the daily job.

For each user, over the items the Assets tab lists that are still owned:

- **warranty**: from `WARRANTY_DAYS` days before the warranty that ends last (standard or
  extended) ends, until the day it ends.
- **return**: from `RETURN_DAYS` days before the last day to return the item, until that day.

A reminder is sent on any day in its window, not only on the first, so a missed run or an invoice
uploaded late still gets one. `reminders_sent` makes it exactly one: its key names the invoice, the
line number and the date, so a changed date gets a new reminder. The user turns each kind off in
Settings (`users.notify_warranty_expiry`, `users.notify_return_window`).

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

from app.assets.service import AssetRow, list_assets, today
from app.db import get_sessionmaker, user_session
from app.models import ReminderSent, User, UserStatus
from app.models.asset import AssetStatus
from app.notifications.service import notify

log = logging.getLogger(__name__)

WARRANTY_DAYS = 30
RETURN_DAYS = 2
NOTIFICATION_TYPE = "reminder"
MAX_ITEM_LENGTH = 120


class ReminderKind(StrEnum):
    WARRANTY = "warranty"
    RETURN = "return"


@dataclass(frozen=True)
class Due:
    kind: ReminderKind
    row: AssetRow
    on: dt.date  # the warranty's last day, or the last day to return

    @property
    def key(self) -> str:
        return f"{self.kind.value}:{self.row.invoice.id}:{self.row.line.line_no}:{self.on}"


@dataclass(frozen=True)
class Preferences:
    warranty: bool = True
    returns: bool = True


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


def remind_user(db: Session, user_id: uuid.UUID, prefs: Preferences, day: dt.date) -> int:
    """Send the user's due reminders not sent before. `db` is scoped to the user; the caller
    commits. Returns how many were sent."""
    if not (prefs.warranty or prefs.returns):
        return 0
    sent = 0
    for reminder in due(list_assets(db, user_id), prefs, day):
        claimed = db.scalar(
            insert(ReminderSent)
            .values(user_id=user_id, key=reminder.key, sent_on=day)
            .on_conflict_do_nothing(constraint="uq_reminders_sent_user_id_key")
            .returning(ReminderSent.id)
        )
        if claimed is None:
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
    return sent


def remind_all(day: dt.date | None = None) -> RunResult:
    """Run `remind_user` for every active user, one transaction each."""
    day = day or today()
    with get_sessionmaker()() as db:
        users = db.execute(
            select(User.id, User.notify_warranty_expiry, User.notify_return_window)
            .where(User.status == UserStatus.ACTIVE)
            .order_by(User.created_at)
        ).all()
    out = RunResult(users=len(users))
    for user_id, warranty, returns in users:
        with user_session(user_id) as db:
            out.sent += remind_user(db, user_id, Preferences(warranty, returns), day)
            db.commit()
    log.info("reminders: %d user(s), %d sent", out.users, out.sent)
    return out

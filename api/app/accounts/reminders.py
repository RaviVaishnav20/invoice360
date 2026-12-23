"""The card payment due reminder (S-29.2, architecture §12).

Each active credit card's latest statement that prints a due date (`app.accounts.summary.card_due`)
gets one reminder, sent on any day from `DUE_DAYS` (3) days before the due date until the due
date itself, so a missed daily run still sends it. None is sent when card payments since the
statement date already cover the total due.

`app.assets.reminders` runs this in its daily job and records each one in `reminders_sent` (key
`card_due:<statement id>:<due date>`), so a statement is reminded about once. The user turns it
off in Settings (`users.notify_card_due`).
"""

import datetime as dt
import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy.orm import Session

from app.accounts.summary import CardDue, card_dues
from app.fx.rates import AED
from app.matching.paid_with import account_name

DUE_DAYS = 3


@dataclass(frozen=True)
class DueReminder:
    due: CardDue
    total_aed: Decimal | None
    minimum_aed: Decimal | None

    @property
    def key(self) -> str:
        return f"card_due:{self.due.statement_id}:{self.due.due_date}"

    @property
    def link(self) -> str:
        return f"/accounts?account={self.due.account.id}"


def card_payments_due(db: Session, user_id: uuid.UUID, day: dt.date) -> list[DueReminder]:
    """The cards due a reminder on `day`, before checking which were sent. `db` is scoped to the
    user."""
    out = []
    for due in card_dues(db, user_id):
        if due.is_paid:
            continue
        if not due.due_date - dt.timedelta(days=DUE_DAYS) <= day <= due.due_date:
            continue
        out.append(DueReminder(due, due.aed(db, due.total_due), due.aed(db, due.minimum_due)))
    return out


def _money(currency: str, amount: Decimal) -> str:
    return f"{currency} {amount:,.2f}"


def _price(currency: str, amount: Decimal | None, aed: Decimal | None) -> str | None:
    """AED first, the card's own currency next to it."""
    if amount is None:
        return None
    if currency == AED:
        return _money(AED, amount)
    if aed is None:
        return _money(currency, amount)
    return f"{_money(AED, aed)} ({_money(currency, amount)})"


def _when(on: dt.date, day: dt.date) -> str:
    left = (on - day).days
    if left == 0:
        return "today"
    if left == 1:
        return "tomorrow"
    return f"in {left} days"


def message(reminder: DueReminder, day: dt.date) -> tuple[str, str]:
    """The notification's title and body."""
    due = reminder.due
    card = account_name(due.account) or "your card"
    date = f"{due.due_date.day} {due.due_date:%b %Y}"
    title = f"Card payment due {_when(due.due_date, day)}: {card}"
    total = _price(due.currency, due.total_due, reminder.total_aed)
    minimum = _price(due.currency, due.minimum_due, reminder.minimum_aed)
    if total and minimum:
        body = f"Pay {total} (minimum {minimum}) by {date}."
    elif total or minimum:
        body = f"Pay {total or minimum} by {date}."
    else:
        body = f"The payment is due on {date}."
    return title, body

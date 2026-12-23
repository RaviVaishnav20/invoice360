"""The missing-invoice nudge (S-28.3, architecture §10.4).

A large electronics or appliance purchase with no invoice gets one notification asking for the
invoice, so its warranty is tracked: "AED 3,499 at Sharaf DG has no invoice. Upload it so the
warranty is tracked?"

A card or bank transaction is nudged when:

- it is a debit that counts as spend (`spend_status` `spend`), not a duplicate, an instalment or
  a reversal;
- its spending category is under Electronics or Appliances (the top-level category, any depth
  below it, as `app.categorise.nature` decides durable items);
- it is worth at least `NUDGE_MIN_AED` (500) in AED;
- it was made `WAIT_DAYS` (7) to `MAX_AGE_DAYS` (90) days ago, so an invoice uploaded within a
  week stops it, and a year of old statements uploaded at once doesn't flood the user;
- no invoice is linked to it, nor suggested for it: a suggestion means the invoice is already
  here, waiting to be confirmed.

`app.assets.reminders` runs this in its daily job and records each nudge in `reminders_sent`
(key `missing_invoice:<transaction id>`), so a transaction is nudged once at most. The user turns
it off in Settings (`users.notify_missing_invoice`).

Read in the user's row-level-security scope. Descriptions and merchant names are document
content: never log them.
"""

import datetime as dt
import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import and_, case, exists, func, select
from sqlalchemy.orm import Session

from app.categorise.nature import load_natures
from app.config import get_settings
from app.fx.rates import AED
from app.models import PaymentLink, Transaction
from app.models.payment_link import LinkStatus
from app.models.statement import Direction, SpendStatus

WAIT_DAYS = 7
MAX_AGE_DAYS = 90
MAX_NAME_LENGTH = 60

# Links that mean the invoice is here: paying, or suggested and waiting for the user.
_KNOWN = (LinkStatus.AUTO.value, LinkStatus.USER.value, LinkStatus.SUGGESTED.value)


@dataclass(frozen=True)
class MissingInvoice:
    txn_id: uuid.UUID
    on: dt.date
    amount_aed: Decimal
    amount: Decimal
    currency: str | None
    merchant: str | None

    @property
    def key(self) -> str:
        return f"missing_invoice:{self.txn_id}"


def missing_invoices(db: Session, user_id: uuid.UUID, day: dt.date) -> list[MissingInvoice]:
    """The user's transactions due a nudge on `day`, oldest first, before checking which were
    nudged before. `db` is scoped to the user."""
    categories = [cid for cid, nature in load_natures(db).items() if nature.by_threshold]
    if not categories:
        return []
    made = func.coalesce(Transaction.txn_date, Transaction.post_date)
    aed = func.coalesce(
        Transaction.amount_aed, case((Transaction.currency == AED, Transaction.amount))
    )
    linked = exists().where(
        and_(
            PaymentLink.txn_id == Transaction.id,
            PaymentLink.user_id == Transaction.user_id,
            PaymentLink.status.in_(_KNOWN),
        )
    )
    rows = db.execute(
        select(
            Transaction.id,
            made,
            aed,
            Transaction.amount,
            Transaction.currency,
            Transaction.merchant,
        )
        .where(
            Transaction.user_id == user_id,
            Transaction.direction == Direction.DEBIT.value,
            Transaction.spend_status == SpendStatus.SPEND.value,
            Transaction.duplicate_of_id.is_(None),
            Transaction.instalment_of_id.is_(None),
            Transaction.reversal_of_id.is_(None),
            Transaction.category_id.in_(categories),
            aed >= get_settings().nudge_min_aed,
            made.between(day - dt.timedelta(days=MAX_AGE_DAYS), day - dt.timedelta(days=WAIT_DAYS)),
            ~linked,
        )
        .order_by(made, Transaction.id)
    ).all()
    return [
        MissingInvoice(txn_id, on, amount_aed, amount, currency, merchant)
        for txn_id, on, amount_aed, amount, currency, merchant in rows
    ]


def _money(currency: str, amount: Decimal) -> str:
    """ "AED 3,499" for a whole amount, else "AED 3,499.50"."""
    whole = amount == amount.to_integral_value()
    return f"{currency} {amount:,.0f}" if whole else f"{currency} {amount:,.2f}"


def message(nudge: MissingInvoice) -> tuple[str, str]:
    """The notification's title and body. AED first, with the original currency next to it."""
    price = _money(AED, nudge.amount_aed)
    if nudge.currency and nudge.currency != AED:
        price += f" ({_money(nudge.currency, nudge.amount)})"
    name = (nudge.merchant or "").strip()
    if len(name) > MAX_NAME_LENGTH:
        name = name[: MAX_NAME_LENGTH - 1] + "…"
    where = f" at {name}" if name else f" on {nudge.on.day} {nudge.on:%b %Y}"
    return f"{price}{where} has no invoice", "Upload it so the warranty is tracked?"

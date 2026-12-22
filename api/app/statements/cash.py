"""The cash pool (S-27.4, architecture §10.3).

A cash withdrawal is spend under "Cash", in the currency of the cash: the foreign currency when
the bank printed one (cash taken abroad), otherwise the row's. Receipts paid in cash would count
that money a second time, so each calendar month and currency they draw down a pool:

- **Pool.** The month's withdrawals in that currency (rows typed `cash_withdrawal` that count as
  spend: a withdrawal taken to an exchange house is an own transfer, S-27.2, and never joins).
- **Cash receipts.** Invoices with `payment_method = cash` that count in totals, in the same
  currency, by their spend day's month.
- **Drawn** = the receipts, but never more than the pool and never below zero. **Unaccounted** =
  the pool less what was drawn: the Overview shows it as "Cash (unaccounted)". Receipts beyond
  the pool simply count as normal invoice spend.

So AED 500 withdrawn and a AED 120 cash restaurant receipt give Restaurants 120 (the invoice) and
Cash (unaccounted) 380, 500 in all.

The unaccounted amount in AED is the month's withdrawals in AED times unaccounted ÷ withdrawn,
spread over the withdrawals in proportion to their amounts, so each keeps its day and its account's
country for date ranges, the trend and the country filter. A withdrawal without an AED amount (no
rate yet) still fills the pool but adds no AED. `pools` and `unaccounted` are pure: the Overview
(`app.overview.service`) reads the rows. The spend ledger (S-29.1) will use the same rules.
"""

import datetime as dt
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import Date, and_, cast, func, select
from sqlalchemy.orm import Session

from app.models import Account, Document, DocumentStatus, Invoice, SpendStatus, Transaction, TxnType
from app.models.statement import Direction

ZERO = Decimal(0)
CASH = "cash"  # `invoices.payment_method` of a receipt paid in cash
# Documents whose invoices count as spend, as in the Overview (`app.overview.service.INCLUDED`).
COUNTED = (DocumentStatus.PROCESSED.value, DocumentStatus.NEEDS_REVIEW.value)


@dataclass(frozen=True)
class Withdrawal:
    day: dt.date
    currency: str  # the cash's currency
    amount: Decimal  # in that currency
    aed: Decimal | None  # None: no rate yet
    country: str | None  # the country of the account the cash came from


@dataclass(frozen=True)
class CashReceipt:
    day: dt.date
    currency: str
    amount: Decimal  # the invoice's grand total; a refund is negative


@dataclass(frozen=True)
class Pool:
    month: dt.date  # the first of the month
    currency: str
    withdrawn: Decimal
    receipts: Decimal

    @property
    def drawn(self) -> Decimal:
        """What the cash receipts took from the pool: never below zero, never over it."""
        return max(ZERO, min(self.receipts, self.withdrawn))

    @property
    def unaccounted(self) -> Decimal:
        return self.withdrawn - self.drawn

    @property
    def over(self) -> Decimal:
        """Cash receipts beyond the pool: they count as normal invoice spend."""
        return max(ZERO, self.receipts - self.withdrawn)


Key = tuple[dt.date, str]


def _key(day: dt.date, currency: str) -> Key:
    return day.replace(day=1), currency.upper()


def pools(withdrawals: Iterable[Withdrawal], receipts: Iterable[CashReceipt]) -> dict[Key, Pool]:
    """The pool of each month and currency that has withdrawals or cash receipts."""
    withdrawn: dict[Key, Decimal] = defaultdict(lambda: ZERO)
    spent: dict[Key, Decimal] = defaultdict(lambda: ZERO)
    for w in withdrawals:
        withdrawn[_key(w.day, w.currency)] += w.amount
    for r in receipts:
        spent[_key(r.day, r.currency)] += r.amount
    return {
        key: Pool(key[0], key[1], withdrawn[key], spent[key])
        for key in sorted(set(withdrawn) | set(spent))
    }


@dataclass(frozen=True)
class Unaccounted:
    """A withdrawal's share of its pool's unaccounted cash, in AED (not rounded)."""

    day: dt.date
    country: str | None
    aed: Decimal


def unaccounted(
    withdrawals: Sequence[Withdrawal], receipts: Iterable[CashReceipt]
) -> list[Unaccounted]:
    """The unaccounted cash, spread over the withdrawals that make up each pool."""
    by_key = pools(withdrawals, receipts)
    result = []
    for w in withdrawals:
        pool = by_key[_key(w.day, w.currency)]
        if w.aed is None or pool.withdrawn <= 0:
            continue
        share = w.aed * pool.unaccounted / pool.withdrawn
        if share:
            result.append(Unaccounted(w.day, w.country, share))
    return result


# --- reading the rows ---------------------------------------------------------------------------


def withdrawals_of(db: Session, user_id: uuid.UUID) -> list[Withdrawal]:
    """The user's cash withdrawals that count as spend, in the cash's currency."""
    day = func.coalesce(Transaction.txn_date, Transaction.post_date)
    rows = db.execute(
        select(
            day.label("day"),
            Transaction.amount,
            Transaction.currency,
            Transaction.foreign_amount,
            Transaction.foreign_currency,
            Transaction.amount_aed,
            Account.country,
        )
        .outerjoin(
            Account,
            and_(Account.id == Transaction.account_id, Account.user_id == Transaction.user_id),
        )
        .where(
            Transaction.user_id == user_id,
            Transaction.txn_type == TxnType.CASH_WITHDRAWAL.value,
            Transaction.direction == Direction.DEBIT.value,
            Transaction.spend_status == SpendStatus.SPEND.value,
            day.is_not(None),
        )
    ).all()
    result = []
    for row in rows:
        if row.foreign_currency and row.foreign_amount is not None:
            currency, amount = row.foreign_currency, row.foreign_amount
        elif row.currency:
            currency, amount = row.currency, row.amount
        else:
            continue
        aed = None if row.amount_aed is None else abs(row.amount_aed)
        result.append(Withdrawal(row.day, currency, abs(amount), aed, row.country))
    return result


def receipts_of(db: Session, user_id: uuid.UUID) -> list[CashReceipt]:
    """The user's invoices paid in cash that count as spend (as the Overview counts them), on
    their spend day: their own date, or the UTC day they were uploaded."""
    day = func.coalesce(Invoice.date, cast(func.timezone("UTC", Document.created_at), Date))
    rows = db.execute(
        select(day.label("day"), Invoice.currency, Invoice.grand_total)
        .join(
            Document,
            and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
        )
        .where(
            Invoice.user_id == user_id,
            Invoice.payment_method == CASH,
            Document.status.in_(COUNTED),
            Invoice.counts_in_totals.is_(True),
            Invoice.grand_total.is_not(None),
            Invoice.currency.is_not(None),
        )
    ).all()
    return [CashReceipt(row.day, row.currency, row.grand_total) for row in rows]

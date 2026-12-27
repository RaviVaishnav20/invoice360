"""Invoice totals in AED (S-12.2, architecture §6.2).

Each invoice is converted at the rate for its own date (`app.fx.rates.rate`: the closest earlier
day with a rate). An invoice without a date uses the day its document was uploaded (UTC). The rate
used (`fx_rate`, AED per 1 unit of the invoice currency) and the result (`grand_total_aed`) are
stored on the invoice, next to the original total and currency.

Statement rows are converted when they are saved (`app.statements.save`). `recompute_user` converts
them again too, at the rate for their own date (or their statement's last day, or the upload day),
the same way they were saved: a row that had no rate gets its AED amount, and one whose rate was
corrected follows it (S-34.26). Rows in AED never change. When any amount changed, the transfer
pairs with their costs, and the payment links, are worked out again.

Both stay None when there is no total, no currency, or no rate for that currency yet (an admin can
enter one; `python -m app.fx recompute` then fills them in). The document is not failed for it.

`fx_rate` is stored with `RATE_PLACES` decimals, and the AED total is computed from the stored rate,
so `grand_total * fx_rate` rounded to fils always gives the stored `grand_total_aed`.
"""

import datetime as dt
import logging
import uuid
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql import FromClause

from app.categorise.nature import refresh_invoice_natures
from app.db import get_sessionmaker, user_session
from app.fx.rates import AED, RATES, NoRate, rate
from app.models import Document, Invoice, Statement, Transaction, User

log = logging.getLogger(__name__)

RATE_PLACES = Decimal("0.000000000001")  # NUMERIC(24,12)
FILS = Decimal("0.01")


@dataclass(frozen=True)
class Conversion:
    fx_rate: Decimal | None
    grand_total_aed: Decimal | None


NONE = Conversion(None, None)


def to_aed(db: Session, total: Decimal | None, currency: str | None, on: dt.date) -> Conversion:
    """`total` in `currency` on `on`, converted to AED. `NONE` when it can't be converted."""
    if total is None or not currency:
        return NONE
    try:
        found = rate(db, on, currency, AED)
    except (NoRate, ValueError) as exc:
        log.info("fx: no AED rate for %s on %s: %s", currency, on, exc)
        return NONE
    fx_rate = found.rate.quantize(RATE_PLACES, rounding=ROUND_HALF_UP)
    return Conversion(fx_rate, (total * fx_rate).quantize(FILS, rounding=ROUND_HALF_UP))


def conversion_date(invoice_date: dt.date | None, uploaded_at: dt.datetime) -> dt.date:
    """The invoice's own date, or the UTC day its document was uploaded."""
    return invoice_date or uploaded_at.astimezone(dt.UTC).date()


def apply_fx(db: Session, invoice: Invoice, uploaded_at: dt.datetime) -> bool:
    """Set the invoice's `fx_rate` and `grand_total_aed` from its current total, currency and date.
    Returns True when either changed. The caller flushes or commits."""
    result = to_aed(
        db,
        invoice.grand_total,
        invoice.currency,
        conversion_date(invoice.date, uploaded_at),
    )
    changed = (invoice.fx_rate, invoice.grand_total_aed) != (result.fx_rate, result.grand_total_aed)
    if changed:
        invoice.fx_rate = result.fx_rate
        invoice.grand_total_aed = result.grand_total_aed
    return changed


class DisplayConverter:
    """Totals in the user's display currency, worked out when they are read (S-12.3). Display only:
    nothing is stored. Each invoice uses the rate for the same date as its AED amount
    (`conversion_date`), so totals don't move from one day to the next; rates are looked up once
    per date for a request.

    An amount comes back None when there's no AED amount or no rate for the display currency; the
    UI then shows AED."""

    def __init__(self, db: Session, currency: str, rates: FromClause = RATES) -> None:
        self.db = db
        self.currency = currency
        self._table = rates  # fx_rates, or the admin view of it for "view as" (S-15.2)
        self._rates: dict[dt.date, Decimal | None] = {}

    def _rate(self, on: dt.date) -> Decimal | None:
        """Units of the display currency per 1 AED on `on`."""
        if on not in self._rates:
            try:
                self._rates[on] = rate(self.db, on, AED, self.currency, self._table).rate
            except (NoRate, ValueError) as exc:
                log.info("fx: no display rate for %s on %s: %s", self.currency, on, exc)
                self._rates[on] = None
        return self._rates[on]

    def total(
        self,
        grand_total: Decimal | None,
        currency: str | None,
        grand_total_aed: Decimal | None,
        on: dt.date,
    ) -> Decimal | None:
        if self.currency == currency and grand_total is not None:
            return grand_total  # the invoice's own amount, without a round trip through AED
        if grand_total_aed is None:
            return None
        if self.currency == AED:
            return grand_total_aed
        found = self._rate(on)
        if found is None:
            return None
        return (grand_total_aed * found).quantize(FILS, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class RecomputeResult:
    invoices: int
    changed: int  # invoices
    without_rate: int  # invoices and statement rows still without an AED amount
    transactions: int = 0  # statement rows whose AED amount changed or was filled in


def recompute_user(db: Session, user_id: uuid.UUID) -> RecomputeResult:
    """Reconvert every invoice and statement row of one user. `db` must be scoped to that user. The
    caller commits."""
    from app.statements.classify import lock_transactions  # they import this module
    from app.statements.transfers import refresh_pairs

    lock_transactions(db, user_id)
    rows = db.execute(
        select(Invoice, Document.created_at)
        .join(Document, (Document.id == Invoice.document_id) & (Document.user_id == user_id))
        .where(Invoice.user_id == user_id)
    ).all()
    changed = without_rate = 0
    for invoice, uploaded_at in rows:
        if apply_fx(db, invoice, uploaded_at):
            changed += 1
            refresh_invoice_natures(db, user_id, invoice.id)  # the AED threshold (S-13.3)
        if invoice.grand_total_aed is None and invoice.grand_total is not None:
            without_rate += 1
    converted, rows_without_rate = _convert_transactions(db, user_id)
    db.flush()
    if changed or converted:
        refresh_pairs(db, user_id)  # transfer costs, then payment links, use the AED amounts
    return RecomputeResult(len(rows), changed, without_rate + rows_without_rate, converted)


def _convert_transactions(db: Session, user_id: uuid.UUID) -> tuple[int, int]:
    """Convert the user's statement rows in another currency than AED, and any row with no AED
    amount yet. Returns how many changed and how many have no rate."""
    from app.statements.save import convert_amount  # it imports this module

    rows = db.execute(
        select(Transaction, Statement.period_end, Document.created_at)
        .join(
            Statement,
            (Statement.id == Transaction.statement_id) & (Statement.user_id == user_id),
        )
        .join(Document, (Document.id == Statement.document_id) & (Document.user_id == user_id))
        .where(
            Transaction.user_id == user_id,
            Transaction.currency.is_not(None),
            or_(Transaction.currency != AED, Transaction.amount_aed.is_(None)),
        )
    ).all()
    changed = without_rate = 0
    rates: dict[str | None, dict[dt.date, Conversion]] = {}
    for row, period_end, uploaded_at in rows:
        on = row.txn_date or period_end or uploaded_at.astimezone(dt.UTC).date()
        by_day = rates.setdefault(row.currency, {})
        result = convert_amount(db, by_day, row.amount, row.currency, on)
        if result.grand_total_aed is None:
            without_rate += 1
        if (row.fx_rate, row.amount_aed) != (result.fx_rate, result.grand_total_aed):
            row.fx_rate, row.amount_aed = result.fx_rate, result.grand_total_aed
            changed += 1
    return changed, without_rate


def recompute_all() -> RecomputeResult:
    """Reconvert every invoice and statement row of every user, one user (and one database
    transaction) at a time."""
    with get_sessionmaker()() as db:
        user_ids = list(db.scalars(select(User.id).order_by(User.created_at)))
    total = changed = without_rate = converted = 0
    for user_id in user_ids:
        with user_session(user_id) as db:
            result = recompute_user(db, user_id)
            db.commit()
        total += result.invoices
        changed += result.changed
        without_rate += result.without_rate
        converted += result.transactions
    log.info(
        "fx: recomputed %d invoice(s) for %d user(s): %d changed, %d statement row(s) changed, "
        "%d without a rate",
        total,
        len(user_ids),
        changed,
        converted,
        without_rate,
    )
    return RecomputeResult(total, changed, without_rate, converted)

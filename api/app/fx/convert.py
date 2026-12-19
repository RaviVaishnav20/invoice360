"""Invoice totals in AED (S-12.2, architecture §6.2).

Each invoice is converted at the rate for its own date (`app.fx.rates.rate`: the closest earlier
day with a rate). An invoice without a date uses the day its document was uploaded (UTC). The rate
used (`fx_rate`, AED per 1 unit of the invoice currency) and the result (`grand_total_aed`) are
stored on the invoice, next to the original total and currency.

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

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_sessionmaker, user_session
from app.fx.rates import AED, NoRate, rate
from app.models import Document, Invoice, User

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


@dataclass(frozen=True)
class RecomputeResult:
    invoices: int
    changed: int
    without_rate: int


def recompute_user(db: Session, user_id: uuid.UUID) -> RecomputeResult:
    """Reconvert every invoice of one user. `db` must be scoped to that user. The caller commits."""
    rows = db.execute(
        select(Invoice, Document.created_at)
        .join(Document, (Document.id == Invoice.document_id) & (Document.user_id == user_id))
        .where(Invoice.user_id == user_id)
    ).all()
    changed = without_rate = 0
    for invoice, uploaded_at in rows:
        if apply_fx(db, invoice, uploaded_at):
            changed += 1
        if invoice.grand_total_aed is None and invoice.grand_total is not None:
            without_rate += 1
    db.flush()
    return RecomputeResult(len(rows), changed, without_rate)


def recompute_all() -> RecomputeResult:
    """Reconvert every invoice of every user, one user (and one transaction) at a time."""
    with get_sessionmaker()() as db:
        user_ids = list(db.scalars(select(User.id).order_by(User.created_at)))
    total = changed = without_rate = 0
    for user_id in user_ids:
        with user_session(user_id) as db:
            result = recompute_user(db, user_id)
            db.commit()
        total += result.invoices
        changed += result.changed
        without_rate += result.without_rate
    log.info(
        "fx: recomputed %d invoice(s) for %d user(s): %d changed, %d without a rate",
        total,
        len(user_ids),
        changed,
        without_rate,
    )
    return RecomputeResult(total, changed, without_rate)

"""Products each user buys often (S-19.2, S-34.16, architecture §11).

For each of a user's products, the days it was bought are the dates of the invoices with a line
item of that product, counted as the Overview counts spending: the document is processed or
needs review, the invoice counts in totals, and an invoice without a date counts on the day it was
uploaded. Two purchases on the same day are one.

A product bought on at least `RECURRING_MIN_PURCHASES` days (3 or more) in the last
`WINDOW_MONTHS` calendar months, this one included, is bought often, whatever the gaps between
those days: online grocery orders come when they come. How regular the gaps are is kept too: the
coefficient of variation (population standard deviation / mean) of the gaps. Below
`RECURRING_MAX_CV` the product has a steady rhythm (milk every 2-4 days is about 0.27), and the
Recurring tab shows "every N days" and when it's next due (`is_regular`).

`detect_for_user` rewrites the user's `recurring_products` rows (new ones added, changed ones
updated, ones that no longer qualify removed) and sets `purchase_nature = consumable` on the line
items of those products. A product that drops out keeps its lines' purchase type until they're
worked out again (an edit, a rate change). Running it twice changes nothing.

It runs after each processed document (`detect_user`, from the pipeline) and nightly for every
user (the Celery task in `app.products.tasks`; `make detect-recurring` runs it by hand), so a
product leaves the list once its purchases age out of the window.
"""

import datetime as dt
import logging
import statistics
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise

from sqlalchemy import Date, and_, cast, delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_sessionmaker, user_session
from app.models import (
    Document,
    DocumentStatus,
    Invoice,
    LineItem,
    PurchaseNature,
    RecurringProduct,
    User,
)

log = logging.getLogger(__name__)

# Documents whose invoices count as purchases (as on the Overview).
COUNTED = (DocumentStatus.PROCESSED.value, DocumentStatus.NEEDS_REVIEW.value)
GAP_PLACES = Decimal("0.01")
WINDOW_MONTHS = 6
CV_PLACES = Decimal("0.001")


def utc_today() -> dt.date:
    """Today in UTC, like the upload day of an undated invoice. Tests replace it."""
    return dt.datetime.now(dt.UTC).date()


def window_start(today: dt.date) -> dt.date:
    """The first day of the window: the first of the month `WINDOW_MONTHS - 1` months back."""
    months = today.year * 12 + today.month - 1 - (WINDOW_MONTHS - 1)
    return dt.date(months // 12, months % 12 + 1, 1)


def is_regular(gap_cv: Decimal, max_cv: Decimal) -> bool:
    """Whether gaps this regular are a steady rhythm worth an "every N days" hint."""
    return gap_cv < max_cv


@dataclass(frozen=True)
class Pattern:
    """How often, and how regularly, one product is bought."""

    purchases: int  # distinct days
    avg_gap_days: Decimal
    gap_cv: Decimal
    first: dt.date
    last: dt.date


def pattern(days: Iterable[dt.date], min_purchases: int) -> Pattern | None:
    """The buying pattern of a product bought on `days` (already within the window), or None
    when it isn't bought often enough. Regular or not: see `is_regular`."""
    unique = sorted(set(days))
    if len(unique) < max(min_purchases, 3):
        return None
    gaps = [(b - a).days for a, b in pairwise(unique)]
    mean = statistics.fmean(gaps)
    cv = statistics.pstdev(gaps) / mean
    return Pattern(
        purchases=len(unique),
        avg_gap_days=Decimal(str(mean)).quantize(GAP_PLACES, rounding=ROUND_HALF_UP),
        gap_cv=Decimal(str(cv)).quantize(CV_PLACES, rounding=ROUND_HALF_UP),
        first=unique[0],
        last=unique[-1],
    )


@dataclass(frozen=True)
class UserResult:
    recurring: int  # products recurring after this run
    added: int
    removed: int
    lines_changed: int  # line items set to consumable


def purchase_days(db: Session, user_id: uuid.UUID) -> dict[uuid.UUID, list[dt.date]]:
    """Every product of the user's, with the distinct days it was bought."""
    uploaded_day = cast(func.timezone("UTC", Document.created_at), Date)
    day = func.coalesce(Invoice.date, uploaded_day).label("day")
    rows = db.execute(
        select(LineItem.product_id, day)
        .join(
            Invoice,
            and_(Invoice.id == LineItem.invoice_id, Invoice.user_id == LineItem.user_id),
        )
        .join(
            Document,
            and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
        )
        .where(
            LineItem.user_id == user_id,
            LineItem.product_id.is_not(None),
            or_(LineItem.line_total.is_(None), LineItem.line_total > 0),  # not a refund line
            Document.status.in_(COUNTED),
            Invoice.counts_in_totals.is_(True),
        )
        .distinct()
    ).all()
    out: dict[uuid.UUID, list[dt.date]] = defaultdict(list)
    for product_id, bought_on in rows:
        if product_id is not None:
            out[product_id].append(bought_on)
    return out


def detect_for_user(db: Session, user_id: uuid.UUID, today: dt.date | None = None) -> UserResult:
    """Rewrite the user's recurring products and mark their lines consumable. `db` is scoped to
    the user; the caller commits."""
    today = today or utc_today()
    since = window_start(today)
    least = get_settings().recurring_min_purchases
    found: dict[uuid.UUID, Pattern] = {}
    for product_id, days in purchase_days(db, user_id).items():
        if (p := pattern((d for d in days if since <= d <= today), least)) is not None:
            found[product_id] = p

    existing = {
        row.product_id: row
        for row in db.scalars(select(RecurringProduct).where(RecurringProduct.user_id == user_id))
    }
    gone = existing.keys() - found.keys()
    if gone:
        db.execute(
            delete(RecurringProduct).where(
                RecurringProduct.user_id == user_id, RecurringProduct.product_id.in_(gone)
            )
        )
    added = 0
    for product_id, p in found.items():
        row = existing.get(product_id)
        if row is None:
            row = RecurringProduct(user_id=user_id, product_id=product_id)
            db.add(row)
            added += 1
        values = (p.purchases, p.avg_gap_days, p.gap_cv, p.first, p.last)
        current = (
            row.purchases,
            row.avg_gap_days,
            row.gap_cv,
            row.first_bought_on,
            row.last_bought_on,
        )
        if values != current:
            row.purchases, row.avg_gap_days, row.gap_cv = values[:3]
            row.first_bought_on, row.last_bought_on = p.first, p.last

    lines_changed = 0
    if found:
        changed = db.execute(
            update(LineItem)
            .where(
                LineItem.user_id == user_id,
                LineItem.product_id.in_(found.keys()),
                LineItem.purchase_nature.is_distinct_from(PurchaseNature.CONSUMABLE.value),
            )
            .values(purchase_nature=PurchaseNature.CONSUMABLE.value)
            .returning(LineItem.id)
            .execution_options(synchronize_session="fetch")
        ).all()
        lines_changed = len(changed)
    db.flush()
    return UserResult(
        recurring=len(found), added=added, removed=len(gone), lines_changed=lines_changed
    )


def recurring_product_ids(db: Session, user_id: uuid.UUID) -> set[uuid.UUID]:
    return set(
        db.scalars(select(RecurringProduct.product_id).where(RecurringProduct.user_id == user_id))
    )


def keep_recurring_consumable(db: Session, user_id: uuid.UUID, lines: Sequence[LineItem]) -> None:
    """Set `purchase_nature = consumable` on those of `lines` whose product is recurring, so
    working out purchase types again (an edit) doesn't undo the nightly job until it next runs."""
    if not any(line.product_id for line in lines):
        return
    ids = recurring_product_ids(db, user_id)
    for line in lines:
        if line.product_id in ids:
            line.purchase_nature = PurchaseNature.CONSUMABLE.value


@dataclass
class RunResult:
    users: int = 0
    recurring: int = 0
    added: int = 0
    removed: int = 0
    lines_changed: int = 0


def detect_user(user_id: uuid.UUID) -> UserResult:
    """`detect_for_user` in a transaction of its own: after a document is processed."""
    with user_session(user_id) as db:
        result = detect_for_user(db, user_id)
        db.commit()
    return result


def detect_all() -> RunResult:
    """Run `detect_for_user` for every user, one transaction each."""
    with get_sessionmaker()() as db:
        user_ids = list(db.scalars(select(User.id).order_by(User.created_at)))
    out = RunResult(users=len(user_ids))
    for user_id in user_ids:
        result = detect_user(user_id)
        out.recurring += result.recurring
        out.added += result.added
        out.removed += result.removed
        out.lines_changed += result.lines_changed
    log.info(
        "recurring: %d user(s), %d recurring product(s) (%d new, %d removed), %d line(s) set "
        "consumable",
        out.users,
        out.recurring,
        out.added,
        out.removed,
        out.lines_changed,
    )
    return out

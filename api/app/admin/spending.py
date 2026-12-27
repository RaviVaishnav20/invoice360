"""What the admin may see of users' spending (S-15.1, architecture §13).

Admin reads of spending data run as the `app_admin` role, which can read only the
`admin_spending_*` views (migration 0026). `as_app_admin` switches the session to that role for one
transaction, so even a mistake in a query can't reach balances, statements, filenames or anything
else outside those views: the database refuses it.

The per-user figures use the Overview's rules (`app.overview.service`), so they match what each
user sees on their own Overview with its default filters, less money sent to others: those rows and
transfer confirmations aren't in the views (S-34.27).

- spend this month: every line of `admin_spending_ledger` (invoices, card and bank spend, cash and
  fees), day from the 1st of this month to today (the "This month" card, S-34.26)
- invoice count: invoices with an AED amount in the last 12 calendar months up to today (the
  "Invoices in range" card)
- needs review: invoices whose document needs review, any date (the alert)
- last upload: the newest document of any status
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import APP_ADMIN_ROLE
from app.overview import service

_SET_ROLE = text(f"SET LOCAL ROLE {APP_ADMIN_ROLE}")


@contextmanager
def as_app_admin(db: Session) -> Iterator[Session]:
    """Run the block in a fresh transaction as `app_admin`, then roll it back (which also ends the
    role switch). Read only: the session must have no pending changes, and nothing written inside
    is kept (app_admin can't write anyway)."""
    if db.new or db.dirty or db.deleted:
        raise RuntimeError("Commit or discard pending changes before switching to app_admin.")
    db.rollback()
    try:
        db.execute(_SET_ROLE)
        yield db
    finally:
        db.rollback()


@dataclass(frozen=True)
class UserActivity:
    invoice_count: int = 0
    spend_this_month_aed: Decimal = Decimal("0.00")
    needs_review: int = 0
    last_upload_at: dt.datetime | None = None


_INVOICES = text(
    """
    SELECT user_id,
           count(*) FILTER (
               WHERE counts_in_totals AND grand_total_aed IS NOT NULL
                 AND spend_day BETWEEN :range_from AND :today
           ) AS invoice_count,
           count(*) FILTER (WHERE document_status = 'needs_review') AS needs_review
    FROM admin_spending_invoices
    GROUP BY user_id
    """
)
_SPEND = text(
    """
    SELECT user_id, coalesce(sum(aed), 0) AS aed
    FROM admin_spending_ledger
    WHERE day BETWEEN :month_from AND :today
    GROUP BY user_id
    """
)
_UPLOADS = text(
    "SELECT user_id, max(created_at) AS last_upload_at FROM admin_spending_documents "
    "GROUP BY user_id"
)


def user_activity(db: Session) -> dict[uuid.UUID, UserActivity]:
    """Activity of every user with any document, by user ID. Users without one aren't listed."""
    today = service.today()
    range_from, _ = service.default_range(today)
    year = {"today": today, "range_from": range_from}
    month = {"today": today, "month_from": service.month_start(today)}
    with as_app_admin(db):
        invoices = {r.user_id: r for r in db.execute(_INVOICES, year)}
        spend = {r.user_id: r.aed for r in db.execute(_SPEND, month)}
        uploads = {r.user_id: r.last_upload_at for r in db.execute(_UPLOADS)}
    result = {}
    for user_id in uploads.keys() | invoices.keys() | spend.keys():
        row = invoices.get(user_id)
        result[user_id] = UserActivity(
            invoice_count=row.invoice_count if row else 0,
            spend_this_month_aed=Decimal(spend.get(user_id, 0)).quantize(Decimal("0.01")),
            needs_review=row.needs_review if row else 0,
            last_upload_at=uploads.get(user_id),
        )
    return result

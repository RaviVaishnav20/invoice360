"""Matching the line items already in the database to products (S-19.1, `make match-products`).

New and edited invoices get products in the pipeline; this fills in the ones saved before. It
goes one user (and one transaction) at a time, and only through invoices that have a line item
without a product, so running it again only redoes lines still unmatched. Unclear names make real
`product_match` AI calls.
"""

import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy import select

from app.db import get_sessionmaker, user_session
from app.models import Invoice, LineItem, User
from app.products.service import match_invoice

log = logging.getLogger(__name__)


@dataclass
class BackfillResult:
    users: int = 0
    invoices: int = 0
    by_method: dict[str, int] = field(default_factory=dict)
    unmatched: int = 0
    asked: int = 0


def backfill(*, use_ai: bool = True) -> BackfillResult:
    """Match every user's line items that have no product yet."""
    with get_sessionmaker()() as db:
        user_ids = list(db.scalars(select(User.id).order_by(User.created_at)))
    out = BackfillResult(users=len(user_ids))
    for user_id in user_ids:
        _backfill_user(user_id, out, use_ai=use_ai)
    log.info(
        "products: backfilled %d invoice(s) for %d user(s): %s, %d unmatched, %d asked",
        out.invoices,
        out.users,
        out.by_method,
        out.unmatched,
        out.asked,
    )
    return out


def _backfill_user(user_id: uuid.UUID, out: BackfillResult, *, use_ai: bool) -> None:
    with user_session(user_id) as db:
        invoices = db.execute(
            select(Invoice.id, Invoice.document_id)
            .where(
                Invoice.id.in_(
                    select(LineItem.invoice_id).where(
                        LineItem.user_id == user_id, LineItem.product_id.is_(None)
                    )
                )
            )
            .order_by(Invoice.created_at)
        ).all()
        for invoice_id, document_id in invoices:
            result = match_invoice(
                db, user_id, invoice_id, document_id=document_id, use_ai=use_ai, only_missing=True
            )
            db.commit()  # one invoice at a time: an interrupted run keeps what it did
            out.invoices += 1
            out.unmatched += result.unmatched
            out.asked += result.asked
            for method, n in result.by_method.items():
                out.by_method[method] = out.by_method.get(method, 0) + n

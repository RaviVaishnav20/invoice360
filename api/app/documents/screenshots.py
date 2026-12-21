"""Order screenshots replaced by the real invoice (S-18.1, architecture §7).

A screenshot of an order page (`doc_kind = order_screenshot`) is provisional: it counts in
spending until the real invoice of the same order arrives. Then the screenshot stops counting
(`counts_in_totals = false`) and points at that invoice (`linked_invoice_id`). Its document keeps
its status: the screenshot stays in the invoice list, marked as replaced.

Once a document finishes the pipeline (`processed` or `needs_review`), its invoice is matched by
order number (compared as `normalise_ref` writes it) with the user's other finished invoices:

- an order screenshot that still counts is replaced by the earliest real invoice of its order;
- a real invoice replaces every screenshot of its order that still counts.

A real invoice is any kind but `order_screenshot`, `payment_proof` (a payment proof is linked by
`app.documents.payments`) and `refund` (money back, linked by `app.documents.bookings`). Payment
proofs linked to a screenshot move to the invoice that replaces it. Only the order number is
compared, not the merchant: on a marketplace the screenshot names the platform (Amazon) while the
invoice names the seller.

This runs before the near-duplicate check (`app.documents.duplicates`), which leaves invoices that
don't count alone. It takes a lock per user and running it again changes nothing. Deleting the real
invoice's document counts the screenshot, and the payment proofs linked to it, again
(`restore_for_deleted`).
"""

import logging
import uuid
from collections.abc import Sequence

from sqlalchemy import and_, select, text, update
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents.refs import normalise_ref
from app.models import Document, DocumentStatus, Invoice
from app.models.invoice import REFUND

log = logging.getLogger(__name__)

S = DocumentStatus

FINISHED = (S.PROCESSED.value, S.NEEDS_REVIEW.value)
ORDER_SCREENSHOT = "order_screenshot"
PAYMENT_PROOF = "payment_proof"
# Never the real invoice of an order: a screenshot, a payment proof (`app.documents.payments`), or
# a refund of it (`app.documents.bookings`).
NOT_REAL = frozenset({ORDER_SCREENSHOT, PAYMENT_PROOF, REFUND})
# Kinds that stop counting while linked to another invoice, and count again when it is deleted.
LINKED_KINDS = (ORDER_SCREENSHOT, PAYMENT_PROOF)


def is_real(invoice: Invoice) -> bool:
    """An invoice that can replace an order screenshot."""
    return invoice.doc_kind not in NOT_REAL


def user_lock(db: Session, user_id: uuid.UUID) -> None:
    """One replacement decision per user at a time. Released at commit or rollback."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"screenshots:{user_id}"},
    )


def _finished_invoices(db: Session, user_id: uuid.UUID, exclude: uuid.UUID) -> Sequence[Invoice]:
    """The user's other invoices whose documents are finished, in upload order."""
    return db.scalars(
        select(Invoice)
        .join(
            Document,
            and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
        )
        .where(
            Invoice.user_id == user_id,
            Invoice.order_no.is_not(None),
            Document.id != exclude,
            Document.status.in_(FINISHED),
        )
        .order_by(Document.seq)
    ).all()


def replace(db: Session, screenshot: Invoice, real: Invoice) -> None:
    """`real` replaces `screenshot`: the screenshot no longer counts, and the payment proofs linked
    to it link to `real`. The caller commits."""
    screenshot.counts_in_totals = False
    screenshot.linked_invoice_id = real.id
    db.execute(
        update(Invoice)
        .where(
            Invoice.user_id == screenshot.user_id,
            Invoice.doc_kind == PAYMENT_PROOF,
            Invoice.linked_invoice_id == screenshot.id,
        )
        .values(linked_invoice_id=real.id)
        .execution_options(synchronize_session=False)
    )
    log.info("order screenshot %s replaced by invoice %s", screenshot.id, real.id)


def replace_screenshots(user_id: uuid.UUID, document_id: uuid.UUID) -> list[uuid.UUID]:
    """Match the finished document's invoice with the user's other invoices of the same order, and
    replace the order screenshots among them. Returns the screenshot invoices replaced. Called by
    the pipeline when a document finishes."""
    with user_session(user_id) as db:
        user_lock(db, user_id)
        document = db.get(Document, document_id)
        if document is None or document.status not in FINISHED:
            return []
        invoice = db.scalar(select(Invoice).where(Invoice.document_id == document.id))
        ref = normalise_ref(invoice.order_no) if invoice is not None else None
        if invoice is None or ref is None or not invoice.counts_in_totals:
            return []
        same_order = [
            other
            for other in _finished_invoices(db, user_id, document.id)
            if normalise_ref(other.order_no) == ref and other.counts_in_totals
        ]
        replaced: list[uuid.UUID] = []
        if invoice.doc_kind == ORDER_SCREENSHOT:
            real = next((other for other in same_order if is_real(other)), None)
            if real is not None:
                replace(db, invoice, real)
                replaced.append(invoice.id)
        elif is_real(invoice):
            for other in same_order:
                if other.doc_kind == ORDER_SCREENSHOT:
                    replace(db, other, invoice)
                    replaced.append(other.id)
        db.commit()
        return replaced


def restore_for_deleted(db: Session, user_id: uuid.UUID, document_ids: list[uuid.UUID]) -> None:
    """The documents are being deleted: the order screenshots their invoices replaced, and the
    payment proofs linked to them, count again. The caller commits."""
    invoice_ids = select(Invoice.id).where(
        Invoice.user_id == user_id, Invoice.document_id.in_(document_ids)
    )
    db.execute(
        update(Invoice)
        .where(
            Invoice.user_id == user_id,
            Invoice.doc_kind.in_(LINKED_KINDS),
            Invoice.linked_invoice_id.in_(invoice_ids),
        )
        .values(counts_in_totals=True, linked_invoice_id=None)
        .execution_options(synchronize_session=False)
    )

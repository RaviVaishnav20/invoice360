"""Background categorisation after an invoice edit (S-13.2).

Saving the detail form categorises new or renamed items at once from overrides, rules and the
cache (no AI call in the request). Any still without a category are sent here, on the `llm`
queue, for the batched AI call. Items without a product are matched here too (S-19.1).
"""

import logging
import uuid

from sqlalchemy import select

from app.categorise.service import categorise_invoice
from app.db import user_session
from app.models import Invoice
from app.products.service import match_invoice
from app.worker import celery_app

log = logging.getLogger(__name__)

TASK_NAME = "categorise.invoice"


@celery_app.task(name=TASK_NAME)
def categorise_invoice_task(user_id: str, invoice_id: str) -> None:
    uid, iid = uuid.UUID(user_id), uuid.UUID(invoice_id)
    with user_session(uid) as db:
        document_id = db.scalar(select(Invoice.document_id).where(Invoice.id == iid))
        if document_id is None:
            log.info("categorise: invoice %s not found for its user", invoice_id)
            return
        categorise_invoice(db, uid, iid, document_id=document_id, only_missing=True)
        match_invoice(db, uid, iid, document_id=document_id, only_missing=True)
        db.commit()


def queue_categorise(user_id: uuid.UUID, invoice_id: uuid.UUID) -> None:
    """Queue the AI pass for an invoice's items without a category or a product. Never fails
    the caller."""
    try:
        categorise_invoice_task.apply_async(args=(str(user_id), str(invoice_id)), queue="llm")
    except Exception as exc:  # noqa: BLE001 - the edit is already saved
        log.error("could not queue categorisation of %s (%s)", invoice_id, type(exc).__name__)

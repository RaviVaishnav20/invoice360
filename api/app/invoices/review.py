"""The review queue's actions (S-8.3, architecture §4.2).

- **Approve as is** accepts a `needs_review` invoice without changing a value: the invoice
  becomes `reviewed` and its document `processed`. The failing checks stay on record in
  `invoices.validation`, so it is still visible what was accepted.
- **Reprocess with…** (admins) reads a `needs_review` invoice again with the provider the admin
  picked. Only invoices are in the queue, and an invoice is in review because its extraction failed
  the checks, so the stage run again is always extraction: the document goes back to `triage`
  (keeping triage's answer), the pick is stored in `documents.llm_override`, and `extract` is
  queued. Saving the new extraction updates the same invoice (`save_invoice` is idempotent).

Both run in the request's session, scoped to the signed-in user: an admin reprocesses only their
own invoices, like everyone else.
"""

import datetime as dt
import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Provider, Stage
from app.documents.states import transition
from app.models import Document, DocumentStatus, Invoice
from app.models.invoice import REVIEW_REVIEWED, REVIEW_UNREVIEWED
from app.pipeline.tasks import queue_stage

log = logging.getLogger(__name__)

S = DocumentStatus

REPROCESS_STAGE = Stage.EXTRACT


class NotInReview(Exception):
    """The invoice's document isn't waiting for review."""


def _load(db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID) -> tuple[Invoice, Document]:
    invoice = db.scalars(
        select(Invoice)
        .where(Invoice.id == invoice_id, Invoice.user_id == user_id)
        .with_for_update()
    ).one_or_none()
    if invoice is None:
        raise LookupError(f"invoice {invoice_id} not found")
    document = db.scalars(
        select(Document).where(Document.id == invoice.document_id, Document.user_id == user_id)
    ).one()
    if document.status != S.NEEDS_REVIEW:
        raise NotInReview(document.status)
    return invoice, document


def approve(db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID) -> None:
    """Accept the invoice as it is. Raises `LookupError` or `NotInReview`. The caller commits."""
    invoice, document = _load(db, user_id, invoice_id)
    invoice.review_status = REVIEW_REVIEWED
    invoice.reviewed_at = dt.datetime.now(dt.UTC)
    transition(db, document, S.PROCESSED, {"stage": "review", "action": "approve"})
    db.flush()
    log.info("invoice %s approved as is", invoice.id)


def reprocess(db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID, provider: Provider) -> None:
    """Read the invoice again with `provider`. Commits, then queues extraction. Raises
    `LookupError` or `NotInReview`."""
    invoice, document = _load(db, user_id, invoice_id)
    transition(
        db,
        document,
        S.TRIAGE,
        {"action": "reprocess", "stage": REPROCESS_STAGE.value, "provider": provider},
    )
    document.llm_override = {**(document.llm_override or {}), REPROCESS_STAGE.value: provider}
    # A new reading needs a new look from the user.
    invoice.review_status = REVIEW_UNREVIEWED
    invoice.reviewed_at = None
    db.commit()
    log.info("invoice %s: reprocessing %s with %s", invoice.id, REPROCESS_STAGE.value, provider)
    try:
        queue_stage(REPROCESS_STAGE.value, str(user_id), str(document.id))
    except Exception:  # saved as triage; it can be queued again later
        log.exception("could not queue document %s", document.id)

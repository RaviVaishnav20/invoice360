"""Validate: the saved invoice checked by plain code (S-7.4, §4.1 stage 7, §6.3).

The results are stored in `invoices.validation`. Any failure moves the document to `needs_review`,
with the failing field paths (never their values) in the event; otherwise the pipeline moves it on
to `processed`. Running the stage again overwrites the same column.
"""

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.documents.states import transition
from app.models import Document, DocumentStatus, Invoice, LineItem
from app.validation.rules import Context, validate_invoice

log = logging.getLogger(__name__)


def revalidate(db: Session, document: Document, invoice: Invoice) -> dict[str, Any]:
    """Run the validators on the saved invoice and store the result in `invoices.validation`.
    Used by this stage and after a user edits the invoice (S-8.2)."""
    lines = list(
        db.scalars(
            select(LineItem).where(LineItem.invoice_id == invoice.id).order_by(LineItem.line_no)
        )
    )
    result = validate_invoice(invoice, lines, Context(received_on=document.created_at.date()))
    invoice.validation = result
    db.flush()
    return result


def validate_document(db: Session, document: Document) -> None:
    invoice = db.scalars(select(Invoice).where(Invoice.document_id == document.id)).one_or_none()
    if invoice is None:
        raise LookupError(f"document {document.id} has no invoice to validate")
    result = revalidate(db, document, invoice)
    failed = sorted(result["fields"])
    log.info(
        "validate: document %s %s (checks=%s)",
        document.id,
        "passed" if result["passed"] else f"needs review on {failed}",
        result["checks"],
    )
    if not result["passed"]:
        transition(
            db, document, DocumentStatus.NEEDS_REVIEW, {"stage": "validate", "fields": failed}
        )

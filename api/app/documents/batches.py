"""Batches: their counts by status, retrying their failed documents, deleting them (S-14.3, §7).

A batch's counts are worked out from its documents on every read, never stored, so they can't
drift. Every query runs in the request's user session (row-level security), with explicit
`user_id` filters as a second layer.
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from app.documents.keys import document_prefix
from app.documents.splitting import in_part_order
from app.documents.states import transition
from app.models import Batch, Document, DocumentEvent, DocumentStatus, Invoice
from app.pipeline.tasks import start_pipeline
from app.storage import Storage

log = logging.getLogger(__name__)


@dataclass
class BatchSummary:
    id: uuid.UUID
    source_channel: str
    created_at: datetime
    # The last time one of its documents changed.
    updated_at: datetime
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def _documents_of(user_id: uuid.UUID, batch_id: uuid.UUID) -> Select[Document]:
    return select(Document).where(Document.user_id == user_id, Document.batch_id == batch_id)


def get_batch(db: Session, user_id: uuid.UUID, batch_id: uuid.UUID) -> Batch | None:
    return db.scalar(select(Batch).where(Batch.id == batch_id, Batch.user_id == user_id))


def list_batches(
    db: Session, user_id: uuid.UUID, *, limit: int, offset: int
) -> tuple[list[BatchSummary], int]:
    """The user's batches that still hold a document, newest first, and how many there are."""
    has_documents = (
        select(Document.id)
        .where(Document.batch_id == Batch.id, Document.user_id == user_id)
        .exists()
    )
    shown = select(Batch).where(Batch.user_id == user_id, has_documents)
    total = db.scalar(select(func.count()).select_from(shown.subquery())) or 0
    batches = db.scalars(
        shown.order_by(Batch.created_at.desc(), Batch.id.desc()).limit(limit).offset(offset)
    ).all()
    summaries = {
        b.id: BatchSummary(b.id, b.source_channel, b.created_at, b.created_at) for b in batches
    }
    if summaries:
        rows = db.execute(
            select(
                Document.batch_id,
                Document.status,
                func.count(),
                func.max(Document.updated_at),
            )
            .where(Document.user_id == user_id, Document.batch_id.in_(summaries))
            .group_by(Document.batch_id, Document.status)
        ).all()
        for batch_id, status, n, updated_at in rows:
            if batch_id is None:  # can't happen: filtered on batch_id
                continue
            summary = summaries[batch_id]
            summary.counts[status] = n
            summary.updated_at = max(summary.updated_at, updated_at)
    return list(summaries.values()), total


def batch_documents(db: Session, user_id: uuid.UUID, batch_id: uuid.UUID) -> list[Document]:
    """The batch's documents in upload order (S-17.3), each part cut from a document right after
    it, in page order (S-34.11), and the receipts cropped from a part right after that part, in
    reading order (S-34.12)."""
    documents = list(db.scalars(_documents_of(user_id, batch_id).order_by(Document.seq)).all())
    parts: dict[uuid.UUID, list[Document]] = {}
    for d in documents:
        if d.split_from is not None:
            parts.setdefault(d.split_from, []).append(d)
    ids = {d.id for d in documents}
    ordered: list[Document] = []

    def add(document: Document) -> None:
        ordered.append(document)
        for part in in_part_order(parts.get(document.id, [])):
            add(part)

    for d in documents:
        if d.split_from is None or d.split_from not in ids:
            add(d)  # its parts are listed after it
    return ordered


def failed_stages(
    db: Session, user_id: uuid.UUID, document_ids: list[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """The stage each of these failed documents last failed at, from its `failed` event."""
    if not document_ids:
        return {}
    rows = db.execute(
        select(DocumentEvent.document_id, DocumentEvent.details)
        .where(
            DocumentEvent.user_id == user_id,
            DocumentEvent.document_id.in_(document_ids),
            DocumentEvent.to_status == DocumentStatus.FAILED,
        )
        .order_by(DocumentEvent.at, DocumentEvent.id)
    ).all()
    stages: dict[uuid.UUID, str] = {}
    for document_id, details in rows:  # later events overwrite earlier ones
        stage = details.get("stage") if isinstance(details, dict) else None
        if isinstance(stage, str):
            stages[document_id] = stage
    return stages


def invoice_count(db: Session, user_id: uuid.UUID, batch_id: uuid.UUID) -> int:
    """How many invoices deleting the batch would delete with it."""
    return (
        db.scalar(
            select(func.count())
            .select_from(Invoice)
            .join(Document, Document.id == Invoice.document_id)
            .where(
                Invoice.user_id == user_id,
                Document.user_id == user_id,
                Document.batch_id == batch_id,
            )
        )
        or 0
    )


def retry_failed(db: Session, user_id: uuid.UUID, batch_id: uuid.UUID) -> list[uuid.UUID]:
    """Queue the batch's failed documents again, from the first stage. Returns their IDs.
    Documents that changed meanwhile are left as they are."""
    failed = db.scalars(
        _documents_of(user_id, batch_id)
        .where(Document.status == DocumentStatus.FAILED)
        .order_by(Document.created_at, Document.id)
        .with_for_update()
    ).all()
    for document in failed:
        transition(db, document, DocumentStatus.QUEUED, {"action": "retry"})
    db.commit()  # publishes the status changes
    for document in failed:
        start_pipeline(user_id, document.id)
    return [d.id for d in failed]


def delete_batch(db: Session, storage: Storage, batch: Batch) -> int:
    """Delete `batch` with its documents (their pages, events and invoices cascade), then their
    files. Returns how many documents were deleted."""
    document_ids = list(
        db.scalars(
            select(Document.id).where(
                Document.user_id == batch.user_id, Document.batch_id == batch.id
            )
        ).all()
    )
    db.delete(batch)
    db.commit()
    for document_id in document_ids:
        try:
            storage.delete_prefix(document_prefix(batch.user_id, document_id))
        except Exception:  # the rows are gone; leftover files are only wasted space
            log.exception("could not delete the files of a deleted document")
    return len(document_ids)

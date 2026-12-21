"""The batches API (S-14.3): the Upload tab's batch list, a batch's documents, and its actions.

    GET    /batches              the user's batches, newest first, with counts by status
    GET    /batches/{id}         one batch with its documents
    POST   /batches/{id}/retry   queue its failed documents again
    DELETE /batches/{id}         delete it, its documents (and their invoices) and their files

Another user's batch is a 404, never a 403, so its existence isn't revealed. Status counts update
live in the browser from `GET /events`, whose messages carry each document's `batch_id`.
"""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi import status as http
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.deps import CurrentUser, UserDB
from app.documents.batches import (
    BatchSummary,
    batch_documents,
    delete_batch,
    failed_stages,
    get_batch,
    invoice_count,
    list_batches,
    retry_failed,
)
from app.models import Batch, DocumentStatus
from app.storage import Storage, get_storage

router = APIRouter(prefix="/batches", tags=["batches"], responses={401: {}})

NOT_FOUND = "Batch not found."

StorageDep = Annotated[Storage, Depends(get_storage)]


class BatchOut(BaseModel):
    id: uuid.UUID
    source_channel: str
    created_at: datetime
    updated_at: datetime
    total: int
    counts: dict[DocumentStatus, int]


class BatchList(BaseModel):
    items: list[BatchOut]
    total: int
    limit: int
    offset: int


class BatchDocumentOut(BaseModel):
    id: uuid.UUID
    original_filename: str
    mime: str
    sha256: str
    page_count: int
    has_file: bool
    status: DocumentStatus
    rejection_reason: str | None
    # For a failed document: the pipeline stage it failed at.
    failed_stage: str | None
    created_at: datetime
    updated_at: datetime


class SkippedOut(BaseModel):
    filename: str
    reason: str


class BatchDetail(BatchOut):
    documents: list[BatchDocumentOut]
    # Files of the batch that were not stored, e.g. a ZIP's unsupported entries (S-17.1).
    skipped: list[SkippedOut]
    # Invoices read from its documents: deleting the batch deletes them too.
    invoice_count: int


class RetryOut(BaseModel):
    retried: int


def _out(summary: BatchSummary) -> BatchOut:
    return BatchOut(
        id=summary.id,
        source_channel=summary.source_channel,
        created_at=summary.created_at,
        updated_at=summary.updated_at,
        total=summary.total,
        counts={DocumentStatus(k): v for k, v in summary.counts.items()},
    )


def _batch(db: Session, user_id: uuid.UUID, batch_id: uuid.UUID) -> Batch:
    batch = get_batch(db, user_id, batch_id)
    if batch is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    return batch


@router.get("", response_model=BatchList)
def get_batches(
    user: CurrentUser,
    db: UserDB,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> BatchList:
    """Batches that still hold a document, newest first."""
    summaries, total = list_batches(db, user.id, limit=limit, offset=offset)
    return BatchList(items=[_out(s) for s in summaries], total=total, limit=limit, offset=offset)


@router.get("/{batch_id}", response_model=BatchDetail, responses={404: {}})
def get_batch_detail(batch_id: uuid.UUID, user: CurrentUser, db: UserDB) -> BatchDetail:
    batch = _batch(db, user.id, batch_id)
    documents = batch_documents(db, user.id, batch.id)
    stages = failed_stages(
        db, user.id, [d.id for d in documents if d.status == DocumentStatus.FAILED]
    )
    summary = BatchSummary(batch.id, batch.source_channel, batch.created_at, batch.created_at)
    for d in documents:
        summary.counts[d.status] = summary.counts.get(d.status, 0) + 1
        summary.updated_at = max(summary.updated_at, d.updated_at)
    return BatchDetail(
        **_out(summary).model_dump(),
        documents=[
            BatchDocumentOut(
                id=d.id,
                original_filename=d.original_filename,
                mime=d.mime,
                sha256=d.sha256,
                page_count=d.page_count,
                has_file=d.original_key is not None,
                status=DocumentStatus(d.status),
                rejection_reason=d.rejection_reason,
                failed_stage=stages.get(d.id),
                created_at=d.created_at,
                updated_at=d.updated_at,
            )
            for d in documents
        ],
        skipped=[SkippedOut.model_validate(s) for s in batch.skipped],
        invoice_count=invoice_count(db, user.id, batch.id),
    )


@router.post("/{batch_id}/retry", response_model=RetryOut, responses={404: {}})
def retry_batch(batch_id: uuid.UUID, user: CurrentUser, db: UserDB) -> RetryOut:
    """Queue the batch's failed documents again. Other documents are left as they are."""
    batch = _batch(db, user.id, batch_id)
    return RetryOut(retried=len(retry_failed(db, user.id, batch.id)))


@router.delete("/{batch_id}", status_code=http.HTTP_204_NO_CONTENT, responses={404: {}})
def remove_batch(batch_id: uuid.UUID, user: CurrentUser, db: UserDB, storage: StorageDep) -> None:
    """Delete the batch, its documents and their invoices, and their files."""
    delete_batch(db, storage, _batch(db, user.id, batch_id))

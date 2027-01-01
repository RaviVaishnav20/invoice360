"""The batches API (S-14.3): the Upload tab's batch list, a batch's documents, and its actions.

    GET    /batches              the user's batches, newest first, with counts by status
    GET    /batches/{id}         one batch with its documents
    POST   /batches/{id}/retry   queue its failed documents again
    DELETE /batches/{id}         delete it, its documents (and their invoices) and their files
    POST   /batches/{id}/suggestions/{sid}/merge    merge a "Merge?" pair (S-17.3)
    POST   /batches/{id}/suggestions/{sid}/dismiss  they're separate: never suggest it again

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
from app.documents.merging import (
    Changed,
    accept,
    dismiss,
    get_suggestion,
    open_suggestions,
)
from app.documents.source import SourceEmail, gmail_accounts
from app.models import Batch, DocumentStatus, MergeSignal, MergeSuggestion
from app.pipeline.save import corrected_documents
from app.storage import Storage, get_storage

router = APIRouter(prefix="/batches", tags=["batches"], responses={401: {}})

NOT_FOUND = "Batch not found."
SUGGESTION_NOT_FOUND = "Suggestion not found."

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
    # The document of this batch its pages were added to, when `merged` (S-17.3).
    merged_into: uuid.UUID | None
    # On a part cut from a document of this batch holding several bills (S-34.11): that document,
    # and the pages of it this part holds.
    split_from: uuid.UUID | None = None
    split_first_page: int | None = None
    split_last_page: int | None = None
    # On a crop of a photo or page holding several receipts: its box (S-34.12).
    split_box: dict[str, object] | None = None
    # What triage said it is (`contract` for a service contract, S-21.4); None before triage.
    doc_kind: str | None
    # For a document imported from Gmail (S-34.2): the email's sender, subject and date, and the
    # Gmail account it came through. None for an upload. Never the email's body.
    source_email: SourceEmail | None = None
    gmail_account: str | None = None
    # Its invoice has the user's corrections, which reading it again (merge, split) replaces: the
    # web asks first (S-36.6).
    corrected: bool = False
    created_at: datetime
    updated_at: datetime


class SuggestionOut(BaseModel):
    """Two neighbouring documents that may be one invoice: "Merge?" (S-17.3)."""

    id: uuid.UUID
    first_id: uuid.UUID
    second_id: uuid.UUID
    signal: MergeSignal


class MergeOut(BaseModel):
    document_id: uuid.UUID  # the document the pages were added to


class SkippedOut(BaseModel):
    filename: str
    reason: str


class BatchDetail(BatchOut):
    documents: list[BatchDocumentOut]
    # Files of the batch that were not stored, e.g. a ZIP's unsupported entries (S-17.1).
    skipped: list[SkippedOut]
    # Invoices read from its documents: deleting the batch deletes them too.
    invoice_count: int
    # "Merge?" suggestions between its documents, both still their own (S-17.3).
    suggestions: list[SuggestionOut]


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
    gmail = gmail_accounts(db, user.id, (d.connected_account_id for d in documents))
    corrected = corrected_documents(db, (d.id for d in documents))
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
                merged_into=d.merged_into,
                split_from=d.split_from,
                split_first_page=d.split_first_page,
                split_last_page=d.split_last_page,
                split_box=d.split_box,
                doc_kind=d.doc_kind,
                source_email=SourceEmail.model_validate(d.source_email) if d.source_email else None,
                gmail_account=gmail.get(d.connected_account_id) if d.connected_account_id else None,
                corrected=d.id in corrected,
                created_at=d.created_at,
                updated_at=d.updated_at,
            )
            for d in documents
        ],
        skipped=[SkippedOut.model_validate(s) for s in batch.skipped],
        invoice_count=invoice_count(db, user.id, batch.id),
        suggestions=[
            SuggestionOut(
                id=s.id, first_id=s.first_id, second_id=s.second_id, signal=MergeSignal(s.signal)
            )
            for s in open_suggestions(db, user.id, batch.id)
        ],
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


def _suggestion(
    db: Session, user_id: uuid.UUID, batch_id: uuid.UUID, suggestion_id: uuid.UUID
) -> MergeSuggestion:
    batch = _batch(db, user_id, batch_id)
    suggestion = get_suggestion(db, user_id, batch.id, suggestion_id)
    if suggestion is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, SUGGESTION_NOT_FOUND)
    return suggestion


@router.post(
    "/{batch_id}/suggestions/{suggestion_id}/merge",
    response_model=MergeOut,
    responses={404: {}, 409: {}},
)
def merge_suggestion(
    batch_id: uuid.UUID,
    suggestion_id: uuid.UUID,
    user: CurrentUser,
    db: UserDB,
    storage: StorageDep,
) -> MergeOut:
    """Merge the pair: the second document's pages are added to the first, which is read again.
    409 when either document changed meanwhile."""
    suggestion = _suggestion(db, user.id, batch_id, suggestion_id)
    try:
        return MergeOut(document_id=accept(db, suggestion, storage))
    except Changed as exc:
        raise HTTPException(http.HTTP_409_CONFLICT, str(exc)) from None


@router.post(
    "/{batch_id}/suggestions/{suggestion_id}/dismiss",
    status_code=http.HTTP_204_NO_CONTENT,
    responses={404: {}},
)
def dismiss_suggestion(
    batch_id: uuid.UUID, suggestion_id: uuid.UUID, user: CurrentUser, db: UserDB
) -> None:
    """The two documents are separate invoices: don't suggest merging them again."""
    dismiss(db, _suggestion(db, user.id, batch_id, suggestion_id))

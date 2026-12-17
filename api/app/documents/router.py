"""The documents API (S-3.1).

    POST   /documents                 upload (multipart: files, optional batch_id and combine)
    GET    /documents                 list, newest first (filter by status and batch)
    GET    /documents/{id}            one document, with its pages and events
    GET    /documents/{id}/file       the file as uploaded
    GET    /documents/{id}/pages/{n}  one page image
    DELETE /documents/{id}            the document and its files

Every query runs in the request's session, scoped to the signed-in user, so row-level security
limits it to their documents; the explicit `user_id` filters are a second layer. Another user's
document is a 404, never a 403, so its existence isn't revealed.
"""

import uuid
from collections.abc import Iterator
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Path,
    Query,
    Response,
    UploadFile,
)
from fastapi import status as http
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import CurrentUser, UserDB
from app.documents.service import (
    MAX_FILES,
    BatchNotFound,
    IncomingFile,
    UploadError,
    delete_document,
    upload_documents,
)
from app.models import Document, DocumentEvent, DocumentPage, DocumentStatus
from app.storage import Storage, get_storage

router = APIRouter(prefix="/documents", tags=["documents"], responses={401: {}})

NOT_FOUND = "Document not found."
PAGE_NOT_FOUND = "Page not found."
NO_SINGLE_FILE = "This document was combined from several files. Open its pages instead."
FILE_MISSING = "The file is missing from storage."

StorageDep = Annotated[Storage, Depends(get_storage)]


# --- Schemas ---


class FileResultOut(BaseModel):
    filename: str
    status: Literal["stored", "duplicate", "rejected"]
    document_id: uuid.UUID | None
    duplicate_of: uuid.UUID | None
    reason: str | None


class UploadOut(BaseModel):
    batch_id: uuid.UUID | None
    results: list[FileResultOut]


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    batch_id: uuid.UUID | None
    source_channel: str
    original_filename: str
    mime: str
    size_bytes: int
    sha256: str
    status: DocumentStatus
    doc_kind: str | None
    page_count: int
    has_file: bool
    duplicate_of: uuid.UUID | None
    rejection_reason: str | None
    created_at: datetime
    updated_at: datetime


class PageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    page_no: int
    mime: str
    width: int | None
    height: int | None
    pdf_kind: str | None  # PDF pages: digital or scanned (S-5.3)


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    from_status: str | None
    to_status: str
    details: dict[str, object] | None
    at: datetime


class DocumentDetail(DocumentOut):
    pages: list[PageOut]
    events: list[EventOut]


class DocumentList(BaseModel):
    items: list[DocumentOut]
    total: int
    limit: int
    offset: int


def _out(document: Document) -> DocumentOut:
    return DocumentOut.model_validate(
        {**_columns(document), "has_file": document.original_key is not None}
    )


def _columns(document: Document) -> dict[str, object]:
    return {c.key: getattr(document, c.key) for c in Document.__table__.columns}


def _get_document(db: Session, user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    document = db.scalar(
        select(Document).where(Document.id == document_id, Document.user_id == user_id)
    )
    if document is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    return document


def _stream(storage: Storage, key: str, mime: str, filename: str) -> StreamingResponse:
    if not storage.exists(key):
        raise HTTPException(http.HTTP_404_NOT_FOUND, FILE_MISSING)
    chunks: Iterator[bytes] = storage.iter_chunks(key)
    return StreamingResponse(
        chunks,
        media_type=mime,
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(filename, safe='')}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# --- Endpoints ---


@router.post(
    "",
    response_model=UploadOut,
    status_code=http.HTTP_201_CREATED,
    responses={404: {}, 422: {"model": UploadOut}},
)
def upload(
    user: CurrentUser,
    db: UserDB,
    storage: StorageDep,
    response: Response,
    files: Annotated[list[UploadFile], File(description=f"Up to {MAX_FILES} files")],
    batch_id: Annotated[uuid.UUID | None, Form()] = None,
    combine: Annotated[bool, Form()] = False,
) -> UploadOut:
    """Store each file as a document in one batch (a new one unless `batch_id` is given), or all
    of them as one document when `combine` is true. Returns a result per file; 422 when none was
    stored."""
    incoming = [IncomingFile(f.filename or "", f.file) for f in files]
    try:
        result = upload_documents(
            db, storage, user.id, incoming, batch_id=batch_id, combine=combine
        )
    except BatchNotFound as exc:
        raise HTTPException(http.HTTP_404_NOT_FOUND, str(exc)) from None
    except UploadError as exc:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    if not result.stored_any:
        response.status_code = http.HTTP_422_UNPROCESSABLE_CONTENT
    return UploadOut.model_validate(result, from_attributes=True)


@router.get("", response_model=DocumentList)
def list_documents(
    user: CurrentUser,
    db: UserDB,
    status: Annotated[list[DocumentStatus] | None, Query()] = None,
    batch_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DocumentList:
    """Newest first. `status` may be given more than once."""
    query = select(Document).where(Document.user_id == user.id)
    if status:
        query = query.where(Document.status.in_([s.value for s in status]))
    if batch_id is not None:
        query = query.where(Document.batch_id == batch_id)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = db.scalars(
        query.order_by(Document.created_at.desc(), Document.id.desc()).limit(limit).offset(offset)
    ).all()
    return DocumentList(items=[_out(d) for d in items], total=total, limit=limit, offset=offset)


@router.get("/{document_id}", response_model=DocumentDetail, responses={404: {}})
def get_document(document_id: uuid.UUID, user: CurrentUser, db: UserDB) -> DocumentDetail:
    document = _get_document(db, user.id, document_id)
    pages = db.scalars(
        select(DocumentPage)
        .where(DocumentPage.document_id == document.id, DocumentPage.user_id == user.id)
        .order_by(DocumentPage.page_no)
    ).all()
    events = db.scalars(
        select(DocumentEvent)
        .where(DocumentEvent.document_id == document.id, DocumentEvent.user_id == user.id)
        .order_by(DocumentEvent.at, DocumentEvent.id)
    ).all()
    return DocumentDetail.model_validate(
        {
            **_out(document).model_dump(),
            "pages": [PageOut.model_validate(p) for p in pages],
            "events": [EventOut.model_validate(e) for e in events],
        }
    )


@router.get("/{document_id}/file", responses={404: {}})
def get_file(
    document_id: uuid.UUID, user: CurrentUser, db: UserDB, storage: StorageDep
) -> StreamingResponse:
    """The file as uploaded."""
    document = _get_document(db, user.id, document_id)
    if document.original_key is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NO_SINGLE_FILE)
    return _stream(storage, document.original_key, document.mime, document.original_filename)


@router.get("/{document_id}/pages/{page_no}", responses={404: {}})
def get_page(
    document_id: uuid.UUID,
    page_no: Annotated[int, Path(ge=1)],
    user: CurrentUser,
    db: UserDB,
    storage: StorageDep,
) -> StreamingResponse:
    """Page `page_no` (from 1) of the document."""
    document = _get_document(db, user.id, document_id)
    page = db.scalar(
        select(DocumentPage).where(
            DocumentPage.document_id == document.id,
            DocumentPage.user_id == user.id,
            DocumentPage.page_no == page_no,
        )
    )
    if page is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, PAGE_NOT_FOUND)
    ext = page.file_key.rsplit(".", 1)[-1]
    filename = f"{document.original_filename.rsplit('.', 1)[0]}-page-{page_no}.{ext}"
    return _stream(storage, page.file_key, page.mime, filename)


@router.delete("/{document_id}", status_code=http.HTTP_204_NO_CONTENT, responses={404: {}})
def remove_document(
    document_id: uuid.UUID, user: CurrentUser, db: UserDB, storage: StorageDep
) -> None:
    """Delete the document, its pages and events, and its files. Duplicates of it stay, no longer
    linked."""
    document = _get_document(db, user.id, document_id)
    delete_document(db, storage, document)

"""The documents API (S-3.1).

    POST   /documents                 upload (multipart: files, optional batch_id, combine and kind)
    GET    /documents                 list, newest first (filter by status and batch)
    GET    /documents/{id}            one document, with its pages and events
    GET    /documents/{id}/file       the file as uploaded
    GET    /documents/{id}/pages/{n}  one page image
    DELETE /documents/{id}            the document and its files
    POST   /documents/delete          several documents and their files at once (S-34.6)
    POST   /documents/{id}/replace           replace the file of a stopped document (S-6.3)
    POST   /documents/{id}/pages/{n}/replace replace one photo of a combined document (S-6.3)
    POST   /documents/{id}/process-anyway    a `not_a_bill` document is a bill after all (S-6.3)
    POST   /documents/{id}/read-as           read it again as the kind the user picks (S-34.21)
    POST   /documents/{id}/keep-kind         not what triage saw: read it as the user said (S-34.21)
    POST   /documents/{id}/split             undo the merges into this document (S-17.3)
    POST   /documents/{id}/password          the password of a `password_needed` PDF (S-24.3), typed
                                             or picked from the saved ones (S-34.5)
    GET    /documents/{id}/receipts          the receipts' boxes of a photo or page holding several
    PUT    /documents/{id}/receipts          mark them, and crop each into a part (S-34.12)

Every query runs in the request's session, scoped to the signed-in user, so row-level security
limits it to their documents; the explicit `user_id` filters are a second layer. Another user's
document is a 404, never a 403, so its existence isn't revealed.
"""

import uuid
from collections.abc import Iterator
from datetime import date, datetime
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
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import CurrentUser, UserDB
from app.documents.cropping import Box
from app.documents.fixes import (
    BadFile,
    Conflict,
    FixError,
    PageMissing,
    keep_kind,
    process_anyway,
    read_as,
    replace_file,
    replace_page,
    retry_unread_pages,
    skip_unread_pages,
    try_again,
)
from app.documents.kinds import KIND_MISMATCH, UserKind, family_of, offered
from app.documents.merging import Changed, MergeError, NotMerged, split
from app.documents.receipts import (
    MAX_BOXES,
    CantMark,
    MarkError,
    mark_receipts,
    mark_target,
    proposed_boxes,
)
from app.documents.service import (
    MAX_FILES,
    BatchNotFound,
    IncomingFile,
    UploadError,
    delete_document,
    delete_documents,
    delete_files,
    upload_documents,
)
from app.documents.source import SourceEmail, gmail_accounts
from app.documents.splitting import parts_of, queue_parts
from app.documents.states import InvalidTransition
from app.models import (
    Contract,
    Document,
    DocumentEvent,
    DocumentPage,
    DocumentStatus,
    Statement,
)
from app.passwords.prompt import (
    Invalid,
    NotNeeded,
    PromptError,
    SavedDidntOpen,
    SavedNotFound,
    Submission,
    TooManyTries,
    WrongPassword,
    open_with_saved,
    prompt_for,
    submit_password,
)
from app.passwords.service import MAX_PASSWORD_LENGTH
from app.pipeline.save import corrected_documents
from app.ratelimit import limit_upload
from app.statements.review import missing_pages
from app.storage import Storage, get_storage

router = APIRouter(prefix="/documents", tags=["documents"], responses={401: {}})

NOT_FOUND = "Document not found."
PAGE_NOT_FOUND = "Page not found."
NO_SINGLE_FILE = "This document was combined from several files. Open its pages instead."
FILE_MISSING = "The file is missing from storage."
UNKNOWN_KIND = "Pick what the file is from the list."

StorageDep = Annotated[Storage, Depends(get_storage)]


# --- Schemas ---


class FileResultOut(BaseModel):
    filename: str
    status: Literal["stored", "duplicate", "rejected"]
    document_id: uuid.UUID | None
    duplicate_of: uuid.UUID | None
    reason: str | None
    # The ZIP this file came out of; `filename` is then its path inside the ZIP (S-17.1).
    archive: str | None = None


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
    # What the user said it is (S-34.21); None is "Detect automatically".
    user_kind: UserKind | None = None
    page_count: int
    has_file: bool
    duplicate_of: uuid.UUID | None
    # The document this one's pages were added to, when `merged` (S-17.3).
    merged_into: uuid.UUID | None
    # On a part cut from a document holding several bills (S-34.11): that document, and the pages
    # of it this part holds.
    split_from: uuid.UUID | None = None
    split_first_page: int | None = None
    split_last_page: int | None = None
    # On a crop (S-34.12): its box on that page, in thousandths of the page.
    split_box: dict[str, object] | None = None
    rejection_reason: str | None
    # For a document imported from Gmail (S-34.2): the email's sender, subject and date, and the
    # Gmail account it came through. None for an upload. Never the email's body.
    source_email: SourceEmail | None = None
    gmail_account: str | None = None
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


class PasswordPromptOut(BaseModel):
    """What the password prompt of a `password_needed` document shows (S-24.3). Never a
    password."""

    model_config = ConfigDict(from_attributes=True)

    bank: str | None  # the bank the file seems to be from
    account_id: uuid.UUID | None  # its account, when the user has exactly one there
    hint: str | None  # the hint saved for that bank
    ask_every_time: bool  # that bank is set to "ask every time"
    attempts_left: int


class StatementPartOut(BaseModel):
    """One statement read from the document; a PDF can join several (S-34.7)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    part_no: int
    period_start: date | None
    period_end: date | None
    # ok, failed or none: its balance checks (S-25.3); None until they ran.
    check_status: str | None


class SplitPartOut(BaseModel):
    """One part cut from a document holding several bills (S-34.11)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    split_first_page: int
    split_last_page: int
    split_box: dict[str, object] | None = None  # a crop's box (S-34.12)
    status: DocumentStatus


class DocumentDetail(DocumentOut):
    pages: list[PageOut]
    events: list[EventOut]
    # Pages that failed the quality check while the document is `unclear_image` (S-6.3).
    failed_pages: list[int]
    # The contract whose terms were read from it, for a `contract` document (S-21.4).
    contract_id: uuid.UUID | None
    # The statement read from it, for a bank or card statement (S-25.3): the first one, when the
    # PDF joins several; all of them, in page order, in `statements` (S-34.7).
    statement_id: uuid.UUID | None = None
    statements: list[StatementPartOut] = []
    # The password prompt, while the document is `password_needed` (S-24.3).
    password: PasswordPromptOut | None = None
    # The parts of the split it belongs to, in page order (S-34.11): its own when it is `split`,
    # its original's (itself among them) when it is a part; empty otherwise.
    split_parts: list[SplitPartOut] = []
    # The file name of the original a part was cut from.
    split_from_filename: str | None = None
    # The document whose receipts can be marked from this one (S-34.12): itself, while its
    # receipts wait to be marked or once they were cropped; a crop's original, when the crop
    # still holds several. None otherwise.
    mark_receipts_on: uuid.UUID | None = None
    # In review because it isn't what the user said (S-34.21): what it looks like instead, as the
    # kind the user would pick. None otherwise.
    looks_like: UserKind | None = None
    # A statement saved without pages the AI model couldn't read (S-34.31): those pages, while
    # they wait for "Retry" or "Continue without"; empty otherwise.
    unread_pages: list[int] = []
    # Its invoice has the user's corrections, which "Read again as…" replaces: the web asks first
    # (S-36.6).
    corrected: bool = False


class ReadAsIn(BaseModel):
    """What to read a document again as: a kind the user can pick, or "auto" (S-34.21)."""

    kind: str

    @field_validator("kind")
    @classmethod
    def _offered(cls, value: str) -> str:
        try:
            offered(value)
        except ValueError:
            raise ValueError(UNKNOWN_KIND) from None
        return value


class DocumentList(BaseModel):
    items: list[DocumentOut]
    total: int
    limit: int
    offset: int


def _out(document: Document, gmail: dict[uuid.UUID, str]) -> DocumentOut:
    columns = _columns(document)
    return DocumentOut.model_validate(
        {
            **columns,
            "has_file": document.original_key is not None,
            "source_email": columns["source_email"] or None,
            "gmail_account": gmail.get(document.connected_account_id)
            if document.connected_account_id
            else None,
        }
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
    responses={404: {}, 422: {"model": UploadOut}, 429: {}},
    dependencies=[Depends(limit_upload)],
)
def upload(
    user: CurrentUser,
    db: UserDB,
    storage: StorageDep,
    response: Response,
    files: Annotated[list[UploadFile], File(description=f"Up to {MAX_FILES} files")],
    batch_id: Annotated[uuid.UUID | None, Form()] = None,
    combine: Annotated[bool, Form()] = False,
    kind: Annotated[str | None, Form(description="What the files are (S-34.21)")] = None,
) -> UploadOut:
    """Store each file as a document in one batch (a new one unless `batch_id` is given), or all
    of them as one document when `combine` is true. `kind` is what the user says they are, or
    "auto" (the default). Returns a result per file; 422 when none was stored."""
    try:
        user_kind = offered(kind)
    except ValueError:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, UNKNOWN_KIND) from None
    incoming = [IncomingFile(f.filename or "", f.file) for f in files]
    try:
        result = upload_documents(
            db, storage, user.id, incoming, batch_id=batch_id, combine=combine, user_kind=user_kind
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
    gmail = gmail_accounts(db, user.id, (d.connected_account_id for d in items))
    return DocumentList(
        items=[_out(d, gmail) for d in items], total=total, limit=limit, offset=offset
    )


def _failed_pages(document: Document) -> list[int]:
    if document.status != DocumentStatus.UNCLEAR_IMAGE or not document.quality:
        return []
    pages = document.quality.get("failed_pages")
    return [p for p in pages if isinstance(p, int)] if isinstance(pages, list) else []


def _detail(db: Session, user_id: uuid.UUID, document: Document) -> DocumentDetail:
    pages = db.scalars(
        select(DocumentPage)
        .where(DocumentPage.document_id == document.id, DocumentPage.user_id == user_id)
        .order_by(DocumentPage.page_no)
    ).all()
    events = db.scalars(
        select(DocumentEvent)
        .where(DocumentEvent.document_id == document.id, DocumentEvent.user_id == user_id)
        .order_by(DocumentEvent.at, DocumentEvent.id)
    ).all()
    statements = db.scalars(
        select(Statement)
        .where(Statement.document_id == document.id, Statement.user_id == user_id)
        .order_by(Statement.part_no)
    ).all()
    return DocumentDetail.model_validate(
        {
            **_out(
                document, gmail_accounts(db, user_id, [document.connected_account_id])
            ).model_dump(),
            "pages": [PageOut.model_validate(p) for p in pages],
            "events": [EventOut.model_validate(e) for e in events],
            "failed_pages": _failed_pages(document),
            "contract_id": db.scalar(
                select(Contract.id).where(
                    Contract.document_id == document.id, Contract.user_id == user_id
                )
            ),
            "statement_id": statements[0].id if statements else None,
            "statements": [StatementPartOut.model_validate(s) for s in statements],
            "password": _prompt(db, document),
            **_split(db, document),
            "mark_receipts_on": mark_target(db, document),
            "looks_like": _looks_like(document),
            "unread_pages": _unread_pages(document),
            "corrected": document.id in corrected_documents(db, [document.id]),
        }
    )


def _unread_pages(document: Document) -> list[int]:
    """A statement's pages waiting for "Retry" or "Continue without" (S-34.31)."""
    if document.status != DocumentStatus.NEEDS_REVIEW:
        return []
    return missing_pages(document)[0]


def _looks_like(document: Document) -> UserKind | None:
    """What a document in review because it isn't what the user said looks like (S-34.21)."""
    triage = document.triage or {}
    if document.status != DocumentStatus.NEEDS_REVIEW or not triage.get(KIND_MISMATCH):
        return None
    doc_kind = triage.get("doc_kind")
    if not triage.get("is_bill") and doc_kind != "travel_record":
        doc_kind = "not_a_bill"
    return family_of(doc_kind if isinstance(doc_kind, str) else None)


def _split(db: Session, document: Document) -> dict[str, object]:
    """The split fields of a document's detail (S-34.11)."""
    original_id = document.id if document.status == DocumentStatus.SPLIT else document.split_from
    if original_id is None:
        return {}
    parts = parts_of(db, original_id)
    original = (
        document
        if original_id == document.id
        else db.scalar(select(Document).where(Document.id == original_id))
    )
    return {
        "split_parts": [SplitPartOut.model_validate(p) for p in parts],
        "split_from_filename": original.original_filename if original is not None else None,
    }


def _prompt(db: Session, document: Document) -> PasswordPromptOut | None:
    prompt = prompt_for(db, document)
    return PasswordPromptOut.model_validate(prompt) if prompt is not None else None


@router.get("/{document_id}", response_model=DocumentDetail, responses={404: {}})
def get_document(document_id: uuid.UUID, user: CurrentUser, db: UserDB) -> DocumentDetail:
    return _detail(db, user.id, _get_document(db, user.id, document_id))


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


class BulkDeleteIn(BaseModel):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=100)


class BulkDeleteOut(BaseModel):
    deleted: int
    # Already gone, or not the user's: nothing to delete, and not an error.
    missing: int


@router.post("/delete", response_model=BulkDeleteOut)
def remove_documents(
    body: BulkDeleteIn, user: CurrentUser, db: UserDB, storage: StorageDep
) -> BulkDeleteOut:
    """Delete the user's documents in `ids`, as `DELETE /documents/{id}` does (S-34.6): all of them
    or, on an error, none (S-34.28). A document that goes with an earlier one in the list (merged
    into it, or cut from it) counts as missing."""
    ids = list(dict.fromkeys(body.ids))  # each once, in the order given
    rows = db.scalars(select(Document).where(Document.id.in_(ids), Document.user_id == user.id))
    found = {row.id: row for row in rows}
    deleted = delete_documents(db, storage, [found[i] for i in ids if i in found])
    return BulkDeleteOut(deleted=deleted, missing=len(ids) - deleted)


# --- Fixing a stopped document (S-6.3) ---

FIX_ERRORS: dict[type[FixError], int] = {
    BadFile: http.HTTP_422_UNPROCESSABLE_CONTENT,
    Conflict: http.HTTP_409_CONFLICT,
    PageMissing: http.HTTP_404_NOT_FOUND,
}
CHANGED_MEANWHILE = "This document changed meanwhile. Reload and try again."


def _fresh_detail(db: Session, user_id: uuid.UUID, document_id: uuid.UUID) -> DocumentDetail:
    """The document as stored now: the pipeline may already have moved it (sessions here keep
    loaded objects after a commit)."""
    db.expire_all()
    return _detail(db, user_id, _get_document(db, user_id, document_id))


def _fix_failed(exc: FixError | InvalidTransition) -> HTTPException:
    if isinstance(exc, InvalidTransition):  # its status moved after we read it
        return HTTPException(http.HTTP_409_CONFLICT, CHANGED_MEANWHILE)
    return HTTPException(FIX_ERRORS[type(exc)], str(exc))


@router.post(
    "/{document_id}/replace",
    response_model=DocumentDetail,
    responses={404: {}, 409: {}, 422: {}},
)
def replace_document_file(
    document_id: uuid.UUID,
    user: CurrentUser,
    db: UserDB,
    storage: StorageDep,
    file: Annotated[UploadFile, File(description="The new file")],
) -> DocumentDetail:
    """Replace the file of a document that stopped (unclear image, not a bill, failed, password
    needed), keeping its ID, and process it again."""
    document = _get_document(db, user.id, document_id)
    try:
        replace_file(db, storage, document, IncomingFile(file.filename or "", file.file))
    except (FixError, InvalidTransition) as exc:
        raise _fix_failed(exc) from None
    return _fresh_detail(db, user.id, document_id)


@router.post(
    "/{document_id}/pages/{page_no}/replace",
    response_model=DocumentDetail,
    responses={404: {}, 409: {}, 422: {}},
)
def replace_document_page(
    document_id: uuid.UUID,
    page_no: Annotated[int, Path(ge=1)],
    user: CurrentUser,
    db: UserDB,
    storage: StorageDep,
    file: Annotated[UploadFile, File(description="The new photo")],
) -> DocumentDetail:
    """Replace the photo page `page_no` came from, in a document combined from several photos,
    and process it again."""
    document = _get_document(db, user.id, document_id)
    try:
        replace_page(db, storage, document, page_no, IncomingFile(file.filename or "", file.file))
    except (FixError, InvalidTransition) as exc:
        raise _fix_failed(exc) from None
    return _fresh_detail(db, user.id, document_id)


@router.post(
    "/{document_id}/process-anyway",
    response_model=DocumentDetail,
    responses={404: {}, 409: {}},
)
def process_document_anyway(
    document_id: uuid.UUID, user: CurrentUser, db: UserDB
) -> DocumentDetail:
    """The user says a document marked `not_a_bill` is a bill: go on to extraction."""
    document = _get_document(db, user.id, document_id)
    try:
        process_anyway(db, document)
    except (FixError, InvalidTransition) as exc:
        db.rollback()
        raise _fix_failed(exc) from None
    return _fresh_detail(db, user.id, document_id)


@router.post(
    "/{document_id}/try-again",
    response_model=DocumentDetail,
    responses={404: {}, 409: {}},
)
def try_document_again(document_id: uuid.UUID, user: CurrentUser, db: UserDB) -> DocumentDetail:
    """Run a document stopped as unclear or failed through the pipeline again (S-34.14)."""
    document = _get_document(db, user.id, document_id)
    try:
        try_again(db, document)
    except (FixError, InvalidTransition) as exc:
        db.rollback()
        raise _fix_failed(exc) from None
    return _fresh_detail(db, user.id, document_id)


@router.post(
    "/{document_id}/retry-pages",
    response_model=DocumentDetail,
    responses={404: {}, 409: {}},
)
def retry_statement_pages(document_id: uuid.UUID, user: CurrentUser, db: UserDB) -> DocumentDetail:
    """Read again the statement pages the AI model couldn't read; the others are reused
    (S-34.31). 409 when no page is waiting."""
    document = _get_document(db, user.id, document_id)
    try:
        retry_unread_pages(db, document)
    except (FixError, InvalidTransition) as exc:
        db.rollback()
        raise _fix_failed(exc) from None
    return _fresh_detail(db, user.id, document_id)


@router.post(
    "/{document_id}/skip-pages",
    response_model=DocumentDetail,
    responses={404: {}, 409: {}},
)
def skip_statement_pages(document_id: uuid.UUID, user: CurrentUser, db: UserDB) -> DocumentDetail:
    """Go on without the statement pages the AI model couldn't read (S-34.31). 409 when no page
    is waiting."""
    document = _get_document(db, user.id, document_id)
    try:
        skip_unread_pages(db, document)
    except (FixError, InvalidTransition) as exc:
        db.rollback()
        raise _fix_failed(exc) from None
    return _fresh_detail(db, user.id, document_id)


@router.post(
    "/{document_id}/read-as",
    response_model=DocumentDetail,
    responses={404: {}, 409: {}},
)
def read_document_as(
    document_id: uuid.UUID, body: ReadAsIn, user: CurrentUser, db: UserDB
) -> DocumentDetail:
    """Read a finished or stopped document again as the kind the user picks, or "auto" (S-34.21).
    409 while it is still being read, or when it can't be read again (merged, split, …)."""
    document = _get_document(db, user.id, document_id)
    try:
        read_as(db, document, offered(body.kind))
    except (FixError, InvalidTransition) as exc:
        db.rollback()
        raise _fix_failed(exc) from None
    return _fresh_detail(db, user.id, document_id)


@router.post(
    "/{document_id}/keep-kind",
    response_model=DocumentDetail,
    responses={404: {}, 409: {}},
)
def keep_document_kind(document_id: uuid.UUID, user: CurrentUser, db: UserDB) -> DocumentDetail:
    """The document isn't what the user said, as triage sees it; the user keeps their kind
    (S-34.21). 409 when it isn't in review for that."""
    document = _get_document(db, user.id, document_id)
    try:
        keep_kind(db, document)
    except (FixError, InvalidTransition) as exc:
        db.rollback()
        raise _fix_failed(exc) from None
    return _fresh_detail(db, user.id, document_id)


@router.post(
    "/{document_id}/split",
    response_model=DocumentDetail,
    responses={404: {}, 409: {}},
)
def split_document(
    document_id: uuid.UUID, user: CurrentUser, db: UserDB, storage: StorageDep
) -> DocumentDetail:
    """Undo the merges into this document: every document merged into it is its own again, and
    all of them are read again. 409 when nothing was merged into it, or it is still being
    processed."""
    document = _get_document(db, user.id, document_id)
    try:
        split(db, document, storage)
    except (MergeError, InvalidTransition) as exc:
        db.rollback()
        message = str(exc) if isinstance(exc, (Changed, NotMerged)) else CHANGED_MEANWHILE
        raise HTTPException(http.HTTP_409_CONFLICT, message) from None
    return _fresh_detail(db, user.id, document_id)


# --- The password of a protected PDF (S-24.3) ---


class PasswordIn(BaseModel):
    """A typed password (`password`), or one of the user's saved ones (`password_id`, S-34.5)."""

    password: str | None = Field(default=None, max_length=MAX_PASSWORD_LENGTH)
    password_id: uuid.UUID | None = None
    save: bool = False
    account_id: uuid.UUID | None = None
    bank: str | None = Field(default=None, max_length=100)
    hint: str | None = Field(default=None, max_length=100)

    def submission(self) -> Submission:
        return Submission(
            password=self.password or "",
            save=self.save,
            account_id=self.account_id,
            bank=self.bank,
            hint=self.hint,
        )

    def __repr__(self) -> str:  # never shows the password
        return f"PasswordIn(save={self.save}, account_id={self.account_id!s}, bank={self.bank!r})"

    __str__ = __repr__


PASSWORD_OR_SAVED = "Enter the password or pick a saved one."  # noqa: S105 - a message

PROMPT_ERRORS: dict[type[PromptError], int] = {
    Invalid: http.HTTP_400_BAD_REQUEST,
    WrongPassword: http.HTTP_400_BAD_REQUEST,
    NotNeeded: http.HTTP_409_CONFLICT,
    TooManyTries: http.HTTP_429_TOO_MANY_REQUESTS,
    SavedNotFound: http.HTTP_404_NOT_FOUND,
    SavedDidntOpen: http.HTTP_400_BAD_REQUEST,
}


@router.post(
    "/{document_id}/password",
    response_model=DocumentDetail,
    responses={400: {}, 404: {}, 409: {}, 429: {}},
)
def give_document_password(
    document_id: uuid.UUID, body: PasswordIn, user: CurrentUser, db: UserDB, storage: StorageDep
) -> DocumentDetail:
    """Open a `password_needed` PDF with the password the user typed, saving it for an account or
    bank when asked, and process it again. A wrong one is a 400 and counts as one of five tries;
    after five, 429 until the file is replaced. With `password_id` instead, one of the user's saved
    passwords is tried (S-34.5): one that doesn't open it is a 400 that costs no try. No answer
    ever carries the password."""
    if (body.password is None) == (body.password_id is None):
        # A 400 with a message the prompt can show, rather than a 422.
        raise HTTPException(http.HTTP_400_BAD_REQUEST, PASSWORD_OR_SAVED)
    document = _get_document(db, user.id, document_id)
    try:
        if body.password_id is not None:
            open_with_saved(db, storage, document, body.password_id)
        else:
            submit_password(db, storage, document, body.submission())
    except (PromptError, InvalidTransition) as exc:
        db.rollback()
        if isinstance(exc, InvalidTransition):
            raise HTTPException(http.HTTP_409_CONFLICT, CHANGED_MEANWHILE) from None
        raise HTTPException(PROMPT_ERRORS[type(exc)], str(exc)) from None
    return _fresh_detail(db, user.id, document_id)


# --- Several receipts in one photo or on one page (S-34.12) ---


class ReceiptBox(BaseModel):
    """A receipt's box, in thousandths of the page's width and height."""

    left: int = Field(ge=0, le=1000)
    top: int = Field(ge=0, le=1000)
    right: int = Field(ge=0, le=1000)
    bottom: int = Field(ge=0, le=1000)

    @model_validator(mode="after")
    def _has_size(self) -> "ReceiptBox":
        if self.right <= self.left or self.bottom <= self.top:
            raise ValueError("a box needs its right and bottom past its left and top")
        return self

    @classmethod
    def of(cls, box: Box) -> "ReceiptBox":
        return cls(left=box.left, top=box.top, right=box.right, bottom=box.bottom)

    def box(self) -> Box:
        return Box(self.left, self.top, self.right, self.bottom)


class ReceiptsOut(BaseModel):
    """What "Mark the receipts" shows: the page, as `GET /documents/{id}/pages/1` serves it, and
    the boxes to start from."""

    page_width: int | None
    page_height: int | None
    boxes: list[ReceiptBox]


class ReceiptsIn(BaseModel):
    boxes: list[ReceiptBox] = Field(min_length=1, max_length=MAX_BOXES)


CANT_MARK = "These receipts can't be marked any more. Reload and try again."


def _markable(db: Session, user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    document = _get_document(db, user_id, document_id)
    if mark_target(db, document) != document.id:
        raise HTTPException(http.HTTP_409_CONFLICT, CANT_MARK)
    return document


@router.get("/{document_id}/receipts", response_model=ReceiptsOut, responses={404: {}, 409: {}})
def get_receipts(document_id: uuid.UUID, user: CurrentUser, db: UserDB) -> ReceiptsOut:
    """The boxes of a photo or page holding several receipts: its crops' once cropped, else the
    ones proposed when they couldn't be told. 409 for a document whose receipts can't be marked."""
    document = _markable(db, user.id, document_id)
    page = db.scalar(
        select(DocumentPage).where(
            DocumentPage.document_id == document.id, DocumentPage.page_no == 1
        )
    )
    return ReceiptsOut(
        page_width=page.width if page is not None else None,
        page_height=page.height if page is not None else None,
        boxes=[ReceiptBox.of(b) for b in proposed_boxes(db, document)],
    )


@router.put(
    "/{document_id}/receipts",
    response_model=DocumentDetail,
    responses={400: {}, 404: {}, 409: {}, 422: {}},
)
def put_receipts(
    document_id: uuid.UUID, body: ReceiptsIn, user: CurrentUser, db: UserDB, storage: StorageDep
) -> DocumentDetail:
    """Crop each marked receipt into a part, and queue the new parts. Marking the same boxes again
    changes nothing; changed boxes replace the crops whose box is gone. Boxes that overlap, are too
    small, or crop to an image too unclear to read are a 400 with a message to show; a box that
    isn't one (outside the page, no size) is a 422."""
    document = _markable(db, user.id, document_id)
    try:
        parts, stale = mark_receipts(db, document, [b.box() for b in body.boxes], storage)
    except (CantMark, InvalidTransition):
        db.rollback()
        raise HTTPException(http.HTTP_409_CONFLICT, CANT_MARK) from None
    except MarkError as exc:
        db.rollback()
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    waiting = [p.id for p in parts if p.status == DocumentStatus.QUALITY]
    db.commit()
    delete_files(storage, stale)
    queue_parts(user.id, waiting)
    return _fresh_detail(db, user.id, document_id)

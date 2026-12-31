"""Fixing a document that stopped: replace its file, retake one page, or process it anyway (S-6.3).

- **Replace file** puts a new upload in place of the document's file (or all its photos), keeps
  the document's ID, clears what the pipeline found, and runs the pipeline again from the start.
- **Retake page N**, for a document combined from several photos, replaces only the photo page N
  was made from. The other photos stay, and the pipeline runs again on all of them.
- **Process anyway**, for a `not_a_bill` document, records that the user says it is a bill and
  sends it on to extraction.
- **Try again**, for a document stopped as `unclear_image` or `failed`, runs the same file
  through the pipeline again from the start, as uploading it again does (S-34.14): after a fix to
  the checks, a document imported from Gmail has no file of the user's to upload again.
- **Read again as…**, for a finished or stopped document, saves what the user now says it is
  (`user_kind`, S-34.21; None is "Detect automatically") and reads it again from triage, or from
  the start when it stopped before triage could be trusted (unclear or failed). Each reading drops
  what an earlier one saved (an invoice, a statement, a contract, flights). It replaces "It is a
  contract" (S-21.4), which is now "Read again as… Contract".
- **Keep my kind**, for a document in review because triage said it isn't what the user said,
  reads it as the user said after all: an invoice or receipt is read as one, a travel document's
  flights are read, and "Other" makes it `not_a_bill` (S-34.21).
- **Retry page N**, for a statement saved without pages the AI model couldn't read (S-34.31),
  reads it again from extraction: the pages already read are reused, so only those pages are sent.
  A page still unread then is listed again at once, with no requeue.
- **Continue without it** leaves those pages out: the document settles on its balance checks
  (`processed`, or `needs_review` when they fail), with a note naming the pages left out.

Replace and retake are open to a document in a status the user can fix (`REPLACEABLE`). The new
file is stored under a new key before the database changes; if they don't commit, it is deleted
again, and the old files are deleted only after the commit. Only files in the document's own
folder are deleted: a part cut from an upload (S-34.11) or a document another was merged into
(S-17.3) points at files of the original or the merged document, which those still need. A file
with the same bytes as one the user already has is refused, so a fix never makes a hidden duplicate.
"""

import hashlib
import logging
import uuid
from collections.abc import Iterable

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.documents.filetypes import PDF, SNIFF_BYTES, TABLE_MIMES, TEXT, FileType, sniff
from app.documents.keys import document_prefix, replacement_key
from app.documents.kinds import KIND_MISMATCH, NOT_A_BILL, TRAVEL_RECORD, UserKind
from app.documents.service import (
    MAX_FILE_BYTES,
    RERUN_ON_REUPLOAD,
    TOO_LARGE,
    UNSUPPORTED_TYPE,
    IncomingFile,
    check_type,
    clean_filename,
    forget_readings,
)
from app.documents.states import REPLACEABLE, transition
from app.models import Document, DocumentPage, DocumentStatus
from app.pipeline.tasks import queue_stage, start_pipeline
from app.statements.extract import forget_page_reads
from app.statements.review import check_saved, missing_pages, parts_of, settle
from app.storage import FileTooLarge, Storage, StoredFile

log = logging.getLogger(__name__)

S = DocumentStatus

NOT_REPLACEABLE = "Only a document that stopped with a problem can be replaced."
TRY_AGAIN_ONLY = "Only a document stopped as unclear or failed can be tried again."
NOT_A_BILL_ONLY = "Only a document marked as not a bill can be processed anyway."
READ_AGAIN_ONLY = "This document can't be read again now. Wait until it finishes."
NO_UNREAD_PAGES = "This statement has no pages waiting to be read."
NOT_A_MISMATCH = "Only a document that isn't what you said can keep your choice."
KEPT_OTHER = "You said this isn't a bill"
ONE_FILE = "This document is a single file. Use Replace file instead."
PAGE_NOT_FOUND = "Page not found."
PAGE_MUST_BE_PHOTO = "A page must be a photo. Use jpg, png, webp or heic."
SAME_FILE = "That's the same file. Choose a new photo or file."
ALREADY_UPLOADED = "You already uploaded this file."


class FixError(Exception):
    """A fix that can't be made, with a message for the user."""


class BadFile(FixError):
    """The new file isn't acceptable (type, size)."""


class Conflict(FixError):
    """The document can't take this fix now, or the file is already uploaded."""


class PageMissing(FixError):
    """The document has no such page."""


def _lock_uploads(db: Session, user_id: uuid.UUID) -> None:
    """The same lock as uploads take (`upload_documents`), so a fix and an upload of the same
    bytes can't both pass the duplicate check."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"documents:{user_id}"},
    )


def _check_not_uploaded(db: Session, document: Document, sha256: str) -> None:
    if sha256 == document.sha256:
        raise Conflict(SAME_FILE)
    other = db.scalar(
        select(Document.id)
        .where(
            Document.user_id == document.user_id,
            Document.sha256 == sha256,
            Document.status != S.DUPLICATE,
            Document.id != document.id,
        )
        .limit(1)
    )
    if other is not None:
        raise Conflict(ALREADY_UPLOADED)


def _store(
    storage: Storage, document: Document, incoming: IncomingFile, file_type: FileType
) -> StoredFile:
    key = replacement_key(document.user_id, document.id, file_type.ext)
    try:
        return storage.save(key, incoming.stream, max_bytes=MAX_FILE_BYTES)
    except FileTooLarge:
        raise BadFile(TOO_LARGE) from None


def _reset_findings(document: Document) -> None:
    """Forget what the pipeline found about the old file."""
    document.doc_kind = None
    document.triage = None
    document.quality = None
    document.rejection_reason = None
    document.password_attempts = 0  # a new file gets five tries of its own (S-24.3)


def _own_files(document: Document, keys: Iterable[str]) -> set[str]:
    """The keys among `keys` in `document`'s own folder: never another document's file."""
    own = document_prefix(document.user_id, document.id) + "/"
    return {key for key in keys if key.startswith(own)}


def _delete_files(storage: Storage, keys: Iterable[str]) -> None:
    for key in keys:
        try:
            storage.delete_prefix(key)
        except Exception:  # the change is committed; a leftover file is only wasted space
            log.exception("could not delete a replaced file")


def _commit_or_discard(db: Session, storage: Storage, new_key: str) -> None:
    try:
        db.commit()
    except BaseException:
        db.rollback()
        _delete_files(storage, [new_key])
        raise


def _page_keys(db: Session, document: Document) -> set[str]:
    rows = db.execute(
        select(DocumentPage.file_key, DocumentPage.source_key).where(
            DocumentPage.document_id == document.id
        )
    ).all()
    return {key for row in rows for key in row}


def replace_file(db: Session, storage: Storage, document: Document, incoming: IncomingFile) -> None:
    """Make `incoming` the document's only file and run the pipeline again. `db` is scoped to the
    document's user. Raises `BadFile` or `Conflict`."""
    if document.status not in REPLACEABLE:
        raise Conflict(NOT_REPLACEABLE)
    file_type = check_type(incoming)
    if file_type is None:
        raise BadFile(UNSUPPORTED_TYPE)
    stored = _store(storage, document, incoming, file_type)
    try:
        _lock_uploads(db, document.user_id)
        _check_not_uploaded(db, document, stored.sha256)
        transition(db, document, S.QUEUED, {"action": "replace_file"})  # locks, checks status
        old_keys = _page_keys(db, document) | (
            {document.original_key} if document.original_key else set()
        )
        db.execute(delete(DocumentPage).where(DocumentPage.document_id == document.id))
        # An image is its own first page until preprocessing; a PDF's or a text file's
        # pages are rendered then. A
        # spreadsheet has no pages (S-25.4).
        has_page = file_type not in (PDF, TEXT) and file_type.mime not in TABLE_MIMES
        if has_page:
            db.add(
                DocumentPage(
                    user_id=document.user_id,
                    document_id=document.id,
                    page_no=1,
                    file_key=stored.key,
                    source_key=stored.key,
                    mime=file_type.mime,
                )
            )
        document.original_filename = clean_filename(incoming.filename)
        document.mime = file_type.mime
        document.size_bytes = stored.size
        document.sha256 = stored.sha256
        document.original_key = stored.key
        document.page_count = 1 if has_page else 0
        _reset_findings(document)
    except BaseException:
        db.rollback()
        _delete_files(storage, [stored.key])
        raise
    _commit_or_discard(db, storage, stored.key)
    log.info("document %s: file replaced", document.id)
    _delete_files(storage, _own_files(document, old_keys - {stored.key}))
    start_pipeline(document.user_id, document.id)


def _hash_sources(storage: Storage, keys: list[str]) -> tuple[str, str, int]:
    """The combined document's hash (its files' hashes in order), mime and total size."""
    hashes: list[str] = []
    mimes: set[str] = set()
    size = 0
    for key in keys:
        digest = hashlib.sha256()
        head = b""
        with storage.open(key) as handle:
            while chunk := handle.read(1024 * 1024):
                if not head:
                    head = chunk[:SNIFF_BYTES]
                digest.update(chunk)
                size += len(chunk)
        file_type = sniff(head)
        mimes.add(file_type.mime if file_type else "application/octet-stream")
        hashes.append(digest.hexdigest())
    combined = hashlib.sha256("\n".join(hashes).encode("ascii")).hexdigest()
    return combined, (mimes.pop() if len(mimes) == 1 else "multipart/mixed"), size


def replace_page(
    db: Session, storage: Storage, document: Document, page_no: int, incoming: IncomingFile
) -> None:
    """Replace the photo page `page_no` was made from, in a document combined from several
    photos, and run the pipeline again. Raises `BadFile`, `Conflict` or `PageMissing`."""
    if document.status not in REPLACEABLE:
        raise Conflict(NOT_REPLACEABLE)
    if document.original_key is not None:
        raise Conflict(ONE_FILE)
    page = db.scalar(
        select(DocumentPage).where(
            DocumentPage.document_id == document.id, DocumentPage.page_no == page_no
        )
    )
    if page is None:
        raise PageMissing(PAGE_NOT_FOUND)
    file_type = check_type(incoming)
    if file_type is None:
        raise BadFile(UNSUPPORTED_TYPE)
    if file_type in (PDF, TEXT) or file_type.mime in TABLE_MIMES:
        raise BadFile(PAGE_MUST_BE_PHOTO)
    stored = _store(storage, document, incoming, file_type)
    try:
        old_source = page.source_key
        rows = list(
            db.scalars(
                select(DocumentPage)
                .where(DocumentPage.document_id == document.id)
                .order_by(DocumentPage.page_no)
            )
        )
        sources = list(
            dict.fromkeys(stored.key if r.source_key == old_source else r.source_key for r in rows)
        )
        sha256, mime, size = _hash_sources(storage, sources)
        _lock_uploads(db, document.user_id)
        _check_not_uploaded(db, document, sha256)
        transition(db, document, S.QUEUED, {"action": "replace_page", "page_no": page_no})
        old_keys = {old_source} | {r.file_key for r in rows if r.source_key == old_source}
        for row in rows:
            if row.source_key != old_source:
                continue
            # Every page made from the old photo (its tiles) now points at the new one; the
            # pipeline makes the pages again from the photos.
            row.source_key = row.file_key = stored.key
            row.mime = file_type.mime
            row.width = row.height = None
            row.source_kind = row.text = row.markdown = row.pdf_kind = None
            row.quality = None
        document.sha256 = sha256
        document.mime = mime
        document.size_bytes = size
        _reset_findings(document)
    except BaseException:
        db.rollback()
        _delete_files(storage, [stored.key])
        raise
    _commit_or_discard(db, storage, stored.key)
    log.info("document %s: page %s replaced", document.id, page_no)
    kept = set(sources) | {stored.key}
    _delete_files(storage, _own_files(document, old_keys - kept))
    start_pipeline(document.user_id, document.id)


def try_again(db: Session, document: Document) -> None:
    """Run a document stopped as unclear or failed through the pipeline again, from its own file.
    Raises `Conflict`."""
    if document.status not in RERUN_ON_REUPLOAD:
        raise Conflict(TRY_AGAIN_ONLY)
    transition(db, document, S.QUEUED, {"action": "try_again"})
    document.doc_kind = None
    document.triage = None
    document.quality = None
    document.rejection_reason = None
    db.commit()
    log.info("document %s: trying again", document.id)
    start_pipeline(document.user_id, document.id)


def process_anyway(db: Session, document: Document) -> None:
    """The user says a `not_a_bill` document is a bill: send it on to extraction. Raises
    `Conflict`."""
    if document.status != S.NOT_A_BILL:
        raise Conflict(NOT_A_BILL_ONLY)
    transition(db, document, S.TRIAGE, {"action": "process_anyway"})
    # The model's answer stays on record, marked as overruled; the kind is left for extraction.
    document.triage = {**(document.triage or {}), "user_says_bill": True}
    document.doc_kind = None
    document.rejection_reason = None
    db.commit()
    log.info("document %s: processing anyway", document.id)
    try:
        queue_stage("extract", str(document.user_id), str(document.id))
    except Exception:  # saved as triage; it can be queued again later
        log.exception("could not queue document %s", document.id)


# Read again from triage (its pages are made and checked), or from the start (it stopped before).
READ_AGAIN_FROM_TRIAGE: frozenset[S] = frozenset({S.PROCESSED, S.NEEDS_REVIEW, S.NOT_A_BILL})
READ_AGAIN: frozenset[S] = READ_AGAIN_FROM_TRIAGE | RERUN_ON_REUPLOAD


def read_as(db: Session, document: Document, user_kind: UserKind | None) -> None:
    """Read a finished or stopped document again as `user_kind` (None: "Detect automatically").
    Raises `Conflict`."""
    if document.status not in READ_AGAIN:
        raise Conflict(READ_AGAIN_ONLY)
    details = {"action": "read_as", "user_kind": user_kind.value if user_kind else None}
    from_triage = document.status in READ_AGAIN_FROM_TRIAGE
    transition(db, document, S.TRIAGE if from_triage else S.QUEUED, details)
    forget_readings(db, document)  # a reading that stops early leaves nothing behind
    document.user_kind = user_kind.value if user_kind else None
    document.triage = None
    document.rejection_reason = None
    document.receipt_boxes = None
    if not from_triage:
        document.quality = None
    db.commit()
    log.info("document %s: reading again as %s", document.id, details["user_kind"] or "detected")
    if not from_triage:
        start_pipeline(document.user_id, document.id)
        return
    try:
        queue_stage("triage", str(document.user_id), str(document.id))
    except Exception:  # saved as triage; it can be queued again later
        log.exception("could not queue document %s", document.id)


def keep_kind(db: Session, document: Document) -> None:
    """Triage said the document isn't what the user said; the user keeps their kind. An invoice
    or receipt is read as one, a travel document's flights are read, and "Other" stops as not a
    bill. Raises `Conflict`."""
    triage = document.triage or {}
    if document.status != S.NEEDS_REVIEW or not triage.get(KIND_MISMATCH) or not document.user_kind:
        raise Conflict(NOT_A_MISMATCH)
    user_kind = UserKind(document.user_kind)
    # The model's answer stays on record, marked as overruled.
    document.triage = {**triage, "user_kept_kind": True}
    if user_kind == UserKind.OTHER:
        transition(db, document, S.NOT_A_BILL, {"action": "keep_kind"})
        document.doc_kind = NOT_A_BILL
        document.rejection_reason = KEPT_OTHER
        db.commit()
        log.info("document %s: kept as not a bill", document.id)
        return
    transition(db, document, S.TRIAGE, {"action": "keep_kind"})
    # A travel document is read for its flights; an invoice's kind is left for extraction.
    document.doc_kind = TRAVEL_RECORD if user_kind == UserKind.TRAVEL else None
    document.rejection_reason = None
    db.commit()
    log.info("document %s: kept as %s", document.id, user_kind.value)
    try:
        queue_stage("extract", str(document.user_id), str(document.id))
    except Exception:  # saved as triage; it can be queued again later
        log.exception("could not queue document %s", document.id)


def _unread_pages(document: Document) -> list[int]:
    """The statement pages waiting for "Retry" or "Continue without" (S-34.31); `Conflict` when
    there are none."""
    unread, _ = missing_pages(document)
    if document.status != S.NEEDS_REVIEW or not unread:
        raise Conflict(NO_UNREAD_PAGES)
    return unread


def retry_unread_pages(db: Session, document: Document) -> None:
    """Read a statement's unread pages again (S-34.31): its extract stage runs again, reusing the
    pages already read. Raises `Conflict`."""
    unread = _unread_pages(document)
    transition(db, document, S.TRIAGE, {"action": "retry_pages", "pages": unread})
    db.commit()
    log.info("document %s: retrying statement pages %s", document.id, unread)
    try:
        queue_stage("extract", str(document.user_id), str(document.id))
    except Exception:  # saved as triage; the stuck check queues it again later
        log.exception("could not queue document %s", document.id)


def skip_unread_pages(db: Session, document: Document) -> None:
    """Leave a statement's unread pages out (S-34.31): they become skipped, the kept page answers
    are deleted, and the document settles on its balance checks. Raises `Conflict`."""
    unread = _unread_pages(document)
    extraction = dict(document.extraction or {})
    statement_info = dict(extraction.get("statement") or {})
    read = dict(statement_info.get("read") or {})
    _, skipped = missing_pages(document)
    read["pages_unread"] = []
    read["pages_skipped"] = sorted({*skipped, *unread})
    statement_info["read"] = read
    extraction["statement"] = statement_info
    document.extraction = extraction
    forget_page_reads(db, document)
    parts = parts_of(db, document)
    if not parts:
        raise Conflict(NO_UNREAD_PAGES)
    results = [check_saved(db, part) for part in parts]
    settle(db, document, parts[-1], results[-1], {"action": "skip_pages", "pages": unread})
    db.commit()
    log.info("document %s: statement pages %s left out", document.id, unread)

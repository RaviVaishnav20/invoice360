"""Storing uploads as documents (S-3.1, architecture §4.1 "Ingest", §7).

Each file is checked (type by content, size while streaming), stored under
`{user_id}/{document_id}/`, hashed, and recorded as a `queued` document with one `document_events`
row (`app.documents.states`). After the commit each new document is queued for the pipeline
(`app.pipeline`). An exact repeat (same SHA-256, same user) is recorded as `duplicate`, pointing
at the first document with those bytes. Its bytes are still stored, so every document owns its
files. The exception is a repeat of a document that stopped with a problem the app may have fixed
since (`RERUN_ON_REUPLOAD`: unclear image, failed): that document runs through the pipeline again
from the start, with the same ID, and the repeat's files are dropped. The result names it as
`stored`.

`combine=True` makes one document from several images, each file becoming a page.

Files are written before the database commit. If the commit fails, the files written by this call
are deleted again, so no stored file is left without its row.
"""

import hashlib
import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import BinaryIO, Literal

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.documents.filetypes import ALLOWED_DESCRIPTION, PDF, SNIFF_BYTES, FileType, sniff
from app.documents.keys import document_prefix, original_key, part_key
from app.documents.states import record_initial, transition
from app.models import (
    Batch,
    Document,
    DocumentPage,
    DocumentStatus,
    SourceChannel,
)
from app.pipeline.tasks import start_pipeline
from app.storage import FileTooLarge, Storage, StoredFile

log = logging.getLogger(__name__)

# Stopped documents that run again when the same file is uploaded again: the problem may be fixed
# in the app since (a threshold, screenshot detection, a provider outage). Not `not_a_bill` (it
# has "Process anyway") nor `password_needed` (the same file needs the same password).
RERUN_ON_REUPLOAD: frozenset[DocumentStatus] = frozenset(
    {DocumentStatus.UNCLEAR_IMAGE, DocumentStatus.FAILED}
)

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_FILES = 50
MAX_FILENAME = 255

UNSUPPORTED_TYPE = f"Not a supported file type. Use {ALLOWED_DESCRIPTION}."
TOO_LARGE = f"Larger than {MAX_FILE_BYTES // (1024 * 1024)} MB."
PDF_IN_COMBINE = "A PDF can't be a page of a combined document. Upload it on its own."
NOT_COMBINED = "Not stored: another file in this combined upload was rejected."

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class UploadError(Exception):
    """The request as a whole is refused (shown to the user)."""


class BatchNotFound(UploadError):
    pass


@dataclass
class IncomingFile:
    filename: str
    stream: BinaryIO


@dataclass
class FileResult:
    filename: str
    status: Literal["stored", "duplicate", "rejected"]
    document_id: uuid.UUID | None = None
    duplicate_of: uuid.UUID | None = None
    reason: str | None = None


@dataclass
class UploadResult:
    batch_id: uuid.UUID | None
    results: list[FileResult] = field(default_factory=list)

    @property
    def stored_any(self) -> bool:
        return any(r.document_id is not None for r in self.results)


@dataclass
class _Checked:
    index: int
    stream: BinaryIO
    file_type: FileType


def clean_filename(name: str | None) -> str:
    """The last path segment of `name`, without control characters, at most 255 characters."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = _CONTROL.sub("", base).strip()
    return base[-MAX_FILENAME:] or "upload"


def check_type(incoming: IncomingFile) -> FileType | None:
    head = incoming.stream.read(SNIFF_BYTES)
    incoming.stream.seek(0)
    return sniff(head)


class _Upload:
    """One upload request: shared state for its files, and cleanup when it fails."""

    def __init__(
        self,
        db: Session,
        storage: Storage,
        user_id: uuid.UUID,
        batch_id: uuid.UUID | None,
        channel: SourceChannel,
    ) -> None:
        self.db = db
        self.storage = storage
        self.user_id = user_id
        self.batch_id = batch_id
        self.channel = channel
        self.written: list[str] = []  # document prefixes to delete if the commit fails

    def batch(self) -> uuid.UUID:
        """The batch for this upload, created with its first document."""
        if self.batch_id is None:
            batch = Batch(user_id=self.user_id, source_channel=self.channel)
            self.db.add(batch)
            self.db.flush()
            self.batch_id = batch.id
        return self.batch_id

    def save(self, document_id: uuid.UUID, key: str, stream: BinaryIO) -> StoredFile:
        prefix = document_prefix(self.user_id, document_id)
        if prefix not in self.written:
            self.written.append(prefix)
        return self.storage.save(key, stream, max_bytes=MAX_FILE_BYTES)

    def discard(self, document_id: uuid.UUID) -> None:
        prefix = document_prefix(self.user_id, document_id)
        self.storage.delete_prefix(prefix)
        if prefix in self.written:
            self.written.remove(prefix)

    def find_original(self, sha256: str) -> Document | None:
        """The user's first non-duplicate document with these bytes."""
        return self.db.scalar(
            select(Document)
            .where(
                Document.user_id == self.user_id,
                Document.sha256 == sha256,
                Document.status != DocumentStatus.DUPLICATE,
            )
            .order_by(Document.created_at, Document.id)
            .limit(1)
        )

    def record(
        self,
        document_id: uuid.UUID,
        *,
        filename: str,
        mime: str,
        size: int,
        sha256: str,
        key: str | None,
        pages: Sequence[tuple[str, str]],  # (file key, mime) in page order
    ) -> FileResult:
        found = self.find_original(sha256)
        if found is not None and found.status in RERUN_ON_REUPLOAD:
            return self.rerun(found, document_id, filename)
        original = found.id if found is not None else None
        status = DocumentStatus.DUPLICATE if original else DocumentStatus.QUEUED
        document = Document(
            id=document_id,
            user_id=self.user_id,
            batch_id=self.batch(),
            source_channel=self.channel,
            original_filename=filename,
            mime=mime,
            size_bytes=size,
            sha256=sha256,
            original_key=key,
            page_count=len(pages),
            status=status,
            duplicate_of=original,
        )
        self.db.add(document)
        self.db.flush()  # a later file in this request may be a duplicate of this one
        for page_no, (page_file, page_mime) in enumerate(pages, start=1):
            self.db.add(
                DocumentPage(
                    user_id=self.user_id,
                    document_id=document_id,
                    page_no=page_no,
                    file_key=page_file,
                    source_key=page_file,
                    mime=page_mime,
                )
            )
        record_initial(self.db, document, {"duplicate_of": str(original)} if original else None)
        return FileResult(
            filename=filename,
            status="duplicate" if original else "stored",
            document_id=document_id,
            duplicate_of=original,
        )

    def rerun(self, document: Document, new_id: uuid.UUID, filename: str) -> FileResult:
        """The same bytes as `document`, which stopped: run it again instead of keeping a copy."""
        self.discard(new_id)
        transition(self.db, document, DocumentStatus.QUEUED, {"action": "uploaded_again"})
        document.doc_kind = None
        document.triage = None
        document.quality = None
        document.rejection_reason = None
        self.db.flush()
        log.info("document %s: uploaded again after stopping; running it again", document.id)
        return FileResult(filename=filename, status="stored", document_id=document.id)

    def single(self, incoming: IncomingFile) -> FileResult:
        filename = clean_filename(incoming.filename)
        file_type = check_type(incoming)
        if file_type is None:
            return FileResult(filename, "rejected", reason=UNSUPPORTED_TYPE)
        document_id = uuid.uuid4()
        key = original_key(self.user_id, document_id, file_type.ext)
        try:
            stored = self.save(document_id, key, incoming.stream)
        except FileTooLarge:
            self.discard(document_id)
            return FileResult(filename, "rejected", reason=TOO_LARGE)
        # An image is its own first page until preprocessing replaces it; PDF pages are
        # rendered then (S-5.3).
        pages = [] if file_type == PDF else [(key, file_type.mime)]
        return self.record(
            document_id,
            filename=filename,
            mime=file_type.mime,
            size=stored.size,
            sha256=stored.sha256,
            key=key,
            pages=pages,
        )

    def combined(self, files: Sequence[IncomingFile]) -> list[FileResult]:
        names = [clean_filename(f.filename) for f in files]
        checked: list[_Checked] = []
        reasons: dict[int, str] = {}
        for index, incoming in enumerate(files):
            file_type = check_type(incoming)
            if file_type is None:
                reasons[index] = UNSUPPORTED_TYPE
            elif file_type == PDF:
                reasons[index] = PDF_IN_COMBINE
            else:
                checked.append(_Checked(index, incoming.stream, file_type))

        document_id = uuid.uuid4()
        stored: list[tuple[StoredFile, FileType]] = []
        if not reasons:
            for page_no, item in enumerate(checked, start=1):
                key = part_key(self.user_id, document_id, page_no, item.file_type.ext)
                try:
                    stored.append((self.save(document_id, key, item.stream), item.file_type))
                except FileTooLarge:
                    reasons[item.index] = TOO_LARGE
                    break
        if reasons:
            self.discard(document_id)
            return [
                FileResult(name, "rejected", reason=reasons.get(index, NOT_COMBINED))
                for index, name in enumerate(names)
            ]

        mimes = {file_type.mime for _, file_type in stored}
        # The document's hash covers its pages' hashes in order, so the same photos in the same
        # order are a duplicate, and in another order they're not.
        joined = "\n".join(s.sha256 for s, _ in stored).encode("ascii")
        result = self.record(
            document_id,
            filename=names[0],
            mime=mimes.pop() if len(mimes) == 1 else "multipart/mixed",
            size=sum(s.size for s, _ in stored),
            sha256=hashlib.sha256(joined).hexdigest(),
            key=None,
            pages=[(s.key, file_type.mime) for s, file_type in stored],
        )
        # Every file of the request maps to the one document.
        return [
            FileResult(name, result.status, result.document_id, result.duplicate_of)
            for name in names
        ]


def upload_documents(
    db: Session,
    storage: Storage,
    user_id: uuid.UUID,
    files: Sequence[IncomingFile],
    *,
    batch_id: uuid.UUID | None = None,
    combine: bool = False,
    channel: SourceChannel = SourceChannel.UPLOAD,
) -> UploadResult:
    """Store `files` for `user_id` and commit. `db` must be scoped to that user. `channel` is
    where the files came from (the Upload tab, the Android share target, the iOS Shortcut). Raises
    `UploadError` when the request as a whole is refused; otherwise returns one result per file."""
    if not files:
        raise UploadError("Choose at least one file.")
    if len(files) > MAX_FILES:
        raise UploadError(f"Upload at most {MAX_FILES} files at a time.")
    if batch_id is not None:
        exists = db.scalar(select(Batch.id).where(Batch.id == batch_id, Batch.user_id == user_id))
        if exists is None:
            raise BatchNotFound("Batch not found.")

    # One upload at a time per user, so two requests carrying the same file can't both become
    # the original. Released at commit or rollback.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"documents:{user_id}"},
    )
    upload = _Upload(db, storage, user_id, batch_id, channel)
    try:
        if combine and len(files) > 1:
            results = upload.combined(files)
        else:
            results = [upload.single(f) for f in files]
        if not any(r.document_id for r in results):
            db.rollback()  # don't keep an empty batch
            return UploadResult(batch_id=batch_id, results=results)
        db.commit()
        # A combined upload maps every file to one document: queue it once.
        queued = list(
            dict.fromkeys(
                r.document_id for r in results if r.status == "stored" and r.document_id is not None
            )
        )
    except BaseException:
        db.rollback()
        for prefix in upload.written:
            try:
                upload.storage.delete_prefix(prefix)
            except Exception:  # keep the original error; an orphan file is only wasted space
                log.exception("could not delete files of a failed upload")
        raise
    for document_id in queued:
        start_pipeline(user_id, document_id)
    return UploadResult(batch_id=upload.batch_id, results=results)


def delete_document(db: Session, storage: Storage, document: Document) -> None:
    """Delete `document` (its pages and events cascade) and then its files."""
    prefix = document_prefix(document.user_id, document.id)
    db.delete(document)
    db.commit()
    try:
        storage.delete_prefix(prefix)
    except Exception:  # the row is gone; leftover files are only wasted space
        log.exception("could not delete the files of a deleted document")

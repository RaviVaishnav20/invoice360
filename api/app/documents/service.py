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

`store_mail_documents` stores the parts of a processed Gmail email the same way (S-32.1): each
one a `gmail` document linked to its email, in one batch per review page, at most once per part.

`combine=True` makes one document from several images, each file becoming a page.

A ZIP is unpacked into the same batch, each entry checked like a single upload; a ZIP that is
unsafe or over a limit is refused as a whole (`app.documents.archive`, S-17.1). Files that are
not stored are listed on the batch (`batches.skipped`) with the reason, so the Upload tab can show
them after a reload.

Files are written before the database commit. If the commit fails, the files written by this call
are deleted again, so no stored file is left without its row.
"""

import hashlib
import io
import logging
import re
import uuid
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import IO, Any, BinaryIO, Literal, cast

from sqlalchemy import delete, or_, select, text
from sqlalchemy.orm import Session

from app.documents import archive as zips
from app.documents.bookings import regroup_for_deleted
from app.documents.filetypes import (
    ALLOWED_DESCRIPTION,
    PDF,
    SNIFF_BYTES,
    TABLE_MIMES,
    TEXT,
    FileType,
    detect,
)
from app.documents.keys import document_prefix, original_key, part_key
from app.documents.kinds import UserKind
from app.documents.screenshots import restore_for_deleted
from app.documents.states import record_initial, transition
from app.flights.sync import sync_flights
from app.models import (
    Batch,
    Document,
    DocumentPage,
    DocumentStatus,
    Invoice,
    SourceChannel,
    Statement,
)
from app.pipeline.tasks import start_pipeline
from app.statements.save import drop_statement, statement_account
from app.statements.special import refresh_accounts
from app.storage import FileTooLarge, Storage, StoredFile
from app.trips.grouping import group_trips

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
# How many skipped files a batch keeps a note of.
MAX_SKIPPED = 1000

UNSUPPORTED_TYPE = f"Not a supported file type. Use {ALLOWED_DESCRIPTION}."
TOO_LARGE = f"Larger than {MAX_FILE_BYTES // (1024 * 1024)} MB."
PDF_IN_COMBINE = "A PDF can't be a page of a combined document. Upload it on its own."
TABLE_IN_COMBINE = "A spreadsheet can't be a page of a combined document. Upload it on its own."
TEXT_IN_COMBINE = "A text file can't be a page of a combined document. Upload it on its own."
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
    # The ZIP this file came out of; `filename` is then its path inside the ZIP.
    archive: str | None = None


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
    return detect(incoming.stream, incoming.filename or "")


class _Upload:
    """One upload request: shared state for its files, and cleanup when it fails."""

    def __init__(
        self,
        db: Session,
        storage: Storage,
        user_id: uuid.UUID,
        batch_id: uuid.UUID | None,
        channel: SourceChannel,
        batch_fields: dict[str, Any] | None = None,
        user_kind: UserKind | None = None,
    ) -> None:
        self.db = db
        self.storage = storage
        self.user_id = user_id
        self.batch_id = batch_id
        self.channel = channel
        self.batch_fields = batch_fields or {}  # set on the batch this upload creates
        self.user_kind = user_kind  # what the user said the files are (S-34.21)
        self.written: list[str] = []  # document prefixes to delete if the commit fails

    def batch(self) -> uuid.UUID:
        """The batch for this upload, created with its first document."""
        if self.batch_id is None:
            batch = Batch(user_id=self.user_id, source_channel=self.channel, **self.batch_fields)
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
        extra: dict[str, Any] | None = None,  # more document columns (a Gmail part's source)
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
            user_kind=self.user_kind,
            page_count=len(pages),
            status=status,
            duplicate_of=original,
            **(extra or {}),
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
        document.user_kind = self.user_kind  # what the user says it is this time (S-34.21)
        document.doc_kind = None
        document.triage = None
        document.quality = None
        document.rejection_reason = None
        self.db.flush()
        log.info("document %s: uploaded again after stopping; running it again", document.id)
        return FileResult(filename=filename, status="stored", document_id=document.id)

    def single(self, incoming: IncomingFile, extra: dict[str, Any] | None = None) -> FileResult:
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
        except zips.UNREADABLE:  # a damaged entry of a ZIP
            self.discard(document_id)
            return FileResult(filename, "rejected", reason=zips.UNREADABLE_ENTRY)
        # An image is its own first page until preprocessing replaces it; PDF pages are
        # rendered then (S-5.3), and a text file's too (S-34.32). A spreadsheet has no pages: it
        # is read as a table (S-25.4).
        has_pages = file_type not in (PDF, TEXT) and file_type.mime not in TABLE_MIMES
        pages = [(key, file_type.mime)] if has_pages else []
        return self.record(
            document_id,
            filename=filename,
            mime=file_type.mime,
            size=stored.size,
            sha256=stored.sha256,
            key=key,
            pages=pages,
            extra=extra,
        )

    def file(self, incoming: IncomingFile) -> list[FileResult]:
        """One uploaded file: a document, or a ZIP's entries as documents."""
        if zips.is_zip(incoming.stream):
            return self.unzip(incoming)
        return [self.single(incoming)]

    def unzip(self, incoming: IncomingFile) -> list[FileResult]:
        """Each entry of the ZIP as a single upload into this batch, or the ZIP refused."""
        name = clean_filename(incoming.filename)
        try:
            with zips.open_zip(incoming.stream) as (archive, entries):
                results = [self.entry(archive, entry) for entry in entries]
        except zips.RefusedZip as exc:
            log.info("refused a ZIP upload: %s", exc)
            return [FileResult(name, "rejected", reason=str(exc))]
        for result in results:
            result.archive = name
        return results

    def entry(self, archive: zipfile.ZipFile, entry: zips.Entry) -> FileResult:
        try:
            with archive.open(entry.info) as stream:
                return self._entry(entry, stream)
        except zips.UNREADABLE:  # damaged before any of it was stored (`single` handles later)
            return FileResult(entry.path, "rejected", reason=zips.UNREADABLE_ENTRY)

    def _entry(self, entry: zips.Entry, stream: IO[bytes]) -> FileResult:
        head = stream.read(SNIFF_BYTES)
        stream.seek(0)
        if detect(stream, entry.path) is None:
            nested = head.startswith(zips.ZIP_MAGIC) and entry.path.lower().endswith(".zip")
            return FileResult(
                entry.path, "rejected", reason=zips.NESTED if nested else UNSUPPORTED_TYPE
            )
        result = self.single(IncomingFile(entry.path, cast(BinaryIO, stream)))
        result.filename = entry.path
        return result

    def note_skipped(self, results: Sequence[FileResult]) -> None:
        """List the rejected files on the batch, when there is one."""
        skipped = [
            {"filename": _shown_name(r), "reason": r.reason or UNSUPPORTED_TYPE}
            for r in results
            if r.status == "rejected"
        ]
        if not skipped or self.batch_id is None:
            return
        batch = self.db.get(Batch, self.batch_id)
        if batch is not None:
            batch.skipped = [*batch.skipped, *skipped][:MAX_SKIPPED]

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
            elif file_type.mime in TABLE_MIMES:
                reasons[index] = TABLE_IN_COMBINE
            elif file_type == TEXT:
                reasons[index] = TEXT_IN_COMBINE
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


def _shown_name(result: FileResult) -> str:
    return f"{result.archive}/{result.filename}" if result.archive else result.filename


def upload_documents(
    db: Session,
    storage: Storage,
    user_id: uuid.UUID,
    files: Sequence[IncomingFile],
    *,
    batch_id: uuid.UUID | None = None,
    combine: bool = False,
    channel: SourceChannel = SourceChannel.UPLOAD,
    user_kind: UserKind | None = None,
) -> UploadResult:
    """Store `files` for `user_id` and commit. `db` must be scoped to that user. `channel` is
    where the files came from (the Upload tab, the Android share target, the iOS Shortcut), and
    `user_kind` what the user said they are (S-34.21; None is "Detect automatically"). Raises
    `UploadError` when the request as a whole is refused; otherwise returns one result per file."""
    if not files:
        raise UploadError("Choose at least one file.")
    if len(files) > MAX_FILES:
        raise UploadError(f"Upload at most {MAX_FILES} files at a time.")
    if batch_id is not None:
        exists = db.scalar(select(Batch.id).where(Batch.id == batch_id, Batch.user_id == user_id))
        if exists is None:
            raise BatchNotFound("Batch not found.")

    _lock_user_documents(db, user_id)
    upload = _Upload(db, storage, user_id, batch_id, channel, user_kind=user_kind)
    try:
        if combine and len(files) > 1:
            results = upload.combined(files)
        else:
            results = [r for f in files for r in upload.file(f)]
        upload.note_skipped(results)
        if not any(r.document_id for r in results):
            if batch_id is None:
                db.rollback()  # don't keep an empty batch
            else:
                db.commit()  # keeps the note of what was skipped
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


@dataclass
class MailPart:
    """One part of an email to store as a document (S-32.1): an attachment, or the email itself
    rendered to a PDF (`part` is then `MAIL_BODY_PART`)."""

    filename: str
    data: bytes = field(repr=False)
    part: int


@dataclass
class MailSource:
    """Where a Gmail import's documents come from, and the review page whose batch they join."""

    connected_account_id: uuid.UUID
    mail_message_id: uuid.UUID
    session_id: uuid.UUID | None
    page: int | None
    source_email: dict[str, Any] = field(repr=False)


def _lock_user_documents(db: Session, user_id: uuid.UUID) -> None:
    """One upload at a time per user, so two requests carrying the same file can't both become
    the original. Released at commit or rollback."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"documents:{user_id}"},
    )


def store_mail_documents(
    db: Session,
    storage: Storage,
    user_id: uuid.UUID,
    source: MailSource,
    parts: Sequence[MailPart],
) -> list[FileResult]:
    """Store the parts of one email as `gmail` documents and commit, together with whatever the
    caller changed in `db`. A part already stored for this email is left alone, so running it
    again adds nothing. The documents join their review page's batch, made with the first of them.
    Returns one result per part stored now."""
    _lock_user_documents(db, user_id)
    batch_id: uuid.UUID | None = None
    if source.session_id is not None:
        batch_id = db.scalar(
            select(Batch.id).where(
                Batch.user_id == user_id,
                Batch.mail_session_id == source.session_id,
                Batch.mail_page == source.page,
            )
        )
    upload = _Upload(
        db,
        storage,
        user_id,
        batch_id,
        SourceChannel.GMAIL,
        batch_fields={"mail_session_id": source.session_id, "mail_page": source.page}
        if source.session_id is not None
        else None,
    )
    stored_parts = set(
        db.scalars(
            select(Document.mail_part).where(
                Document.user_id == user_id, Document.mail_message_id == source.mail_message_id
            )
        )
    )
    extra = {
        "connected_account_id": source.connected_account_id,
        "mail_message_id": source.mail_message_id,
        "source_email": source.source_email,
    }
    try:
        results = [
            upload.single(
                IncomingFile(part.filename, io.BytesIO(part.data)),
                {**extra, "mail_part": part.part},
            )
            for part in parts
            if part.part not in stored_parts
        ]
        upload.note_skipped(results)
        db.commit()
    except BaseException:
        db.rollback()
        for prefix in upload.written:
            try:
                storage.delete_prefix(prefix)
            except Exception:  # keep the original error; an orphan file is only wasted space
                log.exception("could not delete files of a failed Gmail import")
        raise
    for document_id in dict.fromkeys(
        r.document_id for r in results if r.status == "stored" and r.document_id is not None
    ):
        start_pipeline(user_id, document_id)
    return results


def delete_document(db: Session, storage: Storage, document: Document) -> None:
    """Delete `document` (its pages and events cascade, and so do documents merged into it,
    S-17.3, and the parts cut from it, S-34.11) and then the files of all of them."""
    prefixes = remove_document(db, document)
    db.commit()
    delete_files(storage, prefixes)


def delete_documents(db: Session, storage: Storage, documents: Sequence[Document]) -> int:
    """Delete one user's documents as `delete_document` does, all in one commit, working out
    transfers, trips and flights once at the end: that takes seconds, whatever the number
    (S-34.28). Returns how many were deleted; one that went with an earlier one isn't counted."""
    if not documents:
        return 0
    deleted, prefixes = _remove(db, documents)
    db.commit()
    delete_files(storage, prefixes)
    return deleted


def remove_document(db: Session, document: Document) -> list[str]:
    """Delete `document`'s rows as `delete_document` does, without committing. Returns the storage
    prefixes of its files and of the documents that go with it, to delete after the commit."""
    return _remove(db, [document])[1]


def _with_parts(db: Session, document: Document) -> list[uuid.UUID]:
    """The document, those merged into it and the parts cut from it, at any depth: a merged
    document may hold merged ones, and a part parts of its own (S-34.12)."""
    ids = [document.id]
    level = [document.id]
    while level:
        level = list(
            db.scalars(
                select(Document.id).where(
                    Document.user_id == document.user_id,
                    or_(Document.merged_into.in_(level), Document.split_from.in_(level)),
                )
            ).all()
        )
        ids += level
    return ids


def _remove(db: Session, documents: Sequence[Document]) -> tuple[int, list[str]]:
    user_id = documents[0].user_id
    ids: dict[uuid.UUID, None] = {}  # in order, each once
    chosen: list[Document] = []
    for document in documents:
        if document.id not in ids:
            chosen.append(document)
            ids.update(dict.fromkeys(_with_parts(db, document)))
    prefixes = [document_prefix(user_id, d) for d in ids]
    restore_for_deleted(db, user_id, list(ids))  # their invoices no longer replace a screenshot
    regroup_for_deleted(db, user_id, list(ids))  # nor stand for a booking or a purchase
    # Every document going, parts included: each part of a split upload has its own account.
    account_ids = list(
        db.scalars(
            select(Statement.account_id)
            .where(Statement.user_id == user_id, Statement.document_id.in_(list(ids)))
            .distinct()
        )
    )
    db.execute(
        delete(Document)
        .where(Document.user_id == user_id, Document.id.in_(list(ids)))
        .execution_options(synchronize_session="fetch")
    )
    db.flush()  # the invoices, statements and trip items go with them
    refresh_accounts(db, user_id, account_ids)  # rows they held count on other statements
    group_trips(db, user_id)  # trips keep their dates without them, or go
    sync_flights(db, user_id)  # their flights go, unless another document names them
    return len(chosen), prefixes


def forget_readings(db: Session, document: Document) -> None:
    """Drop what the pipeline read from `document` (its invoice, statement, contract and flights)
    as deleting it does, but keep the document: it is about to be read again (S-34.21). Doesn't
    commit."""
    from app.pipeline.contract import drop_contract  # the pipeline imports this module

    ids = [document.id]
    restore_for_deleted(db, document.user_id, ids)
    regroup_for_deleted(db, document.user_id, ids)
    account_id = statement_account(db, document.id)
    db.execute(delete(Invoice).where(Invoice.document_id == document.id))
    drop_contract(db, document)
    drop_statement(db, document)
    document.extraction = None
    document.doc_kind = None
    db.flush()
    refresh_accounts(db, document.user_id, [account_id])
    group_trips(db, document.user_id)
    sync_flights(db, document.user_id)  # a travel record's flights go with its reading


def delete_files(storage: Storage, prefixes: Sequence[str]) -> None:
    """Delete the files under each prefix, once their rows are gone. Never fails."""
    for prefix in prefixes:
        try:
            storage.delete_prefix(prefix)
        except Exception:  # the row is gone; leftover files are only wasted space
            log.exception("could not delete the files of a deleted document")

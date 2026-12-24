"""Turning processed Gmail emails into documents (S-32.1, architecture §8.4).

"Process selected" on the review screen decides emails `processed` and queues their import
(`google.import_messages`, `pipeline` queue). For each email:

1. Under a row lock, an email that isn't `processed`, or is already imported (`import_status =
   done`), is left alone; otherwise an access token is taken and the lock released, so no
   transaction is open while Gmail is read.
2. The message is read from Gmail again (its text was dropped when it was decided). Each PDF or
   image attachment, told by its bytes, becomes a document; images the email's HTML shows by
   Content-ID (logos) don't count. An email with none is rendered to a PDF with headless Chromium
   (`app.google.render`, nothing remote fetched) and that becomes its document.
3. Under the row lock again, the documents are stored (`app.documents.service.
   store_mail_documents`: `source_channel = gmail`, linked to the email and its connected account,
   one batch per review page, at most once per part) and the email is marked `done`, in one
   commit. A second delivery of the same work finds it `done` and adds nothing.

A statement email (the quick read's kind `statement`, S-32.2) also takes CSV and Excel
attachments, which go to the statement pipeline like an uploaded export. It is never rendered: one
with no statement attached ("your e-statement is ready, log in to view it") is marked `failed`
with `NO_STATEMENT`. A password-protected statement is opened with the saved password for the
sender's bank first (`app.passwords.unlock`).

When Gmail can't be read, the account needs reconnecting or rendering fails, the email is marked
`failed` with a short reason, and nothing is stored. Nothing here logs a sender, subject or body.

A failed import is tried again (REVIEW H3): by hand ("Try again" processes it again, and starts
its count of tries again), and by the 5-minute sync of its account (`retry_failed`), up to
`MAX_IMPORT_ATTEMPTS` tries, unless the failure is final (`FINAL`: the email is gone from Gmail,
or a statement email has no statement). The sync also queues again an import still `queued`
after `LOST_AFTER`, whose job was lost.
"""

import datetime as dt
import io
import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import redis
from sqlalchemy import and_, or_, select

from app.db import user_session
from app.documents.filetypes import TABLE_MIMES, detect, sniff
from app.documents.service import (
    MAX_FILE_BYTES,
    MailPart,
    MailSource,
    clean_filename,
    store_mail_documents,
)
from app.google import review
from app.google.gmail import (
    Attachment,
    GmailClient,
    GmailRateLimited,
    Message,
    QuotaBudget,
    parse_message,
)
from app.google.oauth import GoogleError, Http
from app.google.render import EmailContent, RenderError, render_email
from app.google.service import NeedsReconnect, access_token, google_client
from app.models import (
    MAIL_BODY_PART,
    ConnectedAccount,
    ConnectionStatus,
    Decision,
    ImportStatus,
    MailMessage,
)
from app.storage import Storage

log = logging.getLogger(__name__)

# Gmail's answer for a 25 MB file: base64 grows it by a third, plus the JSON around it.
MAX_ATTACHMENT_JSON_BYTES = MAX_FILE_BYTES * 4 // 3 + 64 * 1024
# The email's own images put into its rendering, at most.
MAX_BODY_IMAGES = 10
RENDERED_NAME = "email.pdf"

GONE = "This email is no longer in Gmail."
RENDER_FAILED = "This email couldn't be turned into a document."
QUEUE_FAILED = "This email couldn't be queued for import. Try again."
NO_STATEMENT = "This email has no statement attached."

# Failures that trying again can't fix.
FINAL = frozenset({GONE, NO_STATEMENT})
MAX_IMPORT_ATTEMPTS = 5  # tries, by the sync, before a failed import waits for the user
LOST_AFTER = dt.timedelta(minutes=30)  # an import still `queued` this long lost its job

STATEMENT_KIND = "statement"  # the quick read's kind (`app.google.label.STATEMENT`)

# Attachment types worth downloading; the bytes decide in the end.
_CANDIDATE_MIMES = ("application/pdf", "application/octet-stream", "image/")
_CANDIDATE_EXTS = (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif")
# A statement email's spreadsheets too (S-32.2): banks send CSV or Excel exports.
_TABLE_MIMES = (
    "text/csv",
    "text/comma-separated-values",
    "application/csv",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
)
_TABLE_EXTS = (".csv", ".xlsx")


class NoStatement(Exception):
    """A statement email with no statement file attached."""


@dataclass(frozen=True)
class _Work:
    message_id: uuid.UUID
    account_id: uuid.UUID
    gmail_message_id: str
    session_id: uuid.UUID | None
    page: int | None
    source_email: dict[str, Any] = field(repr=False)
    is_statement: bool
    token: str = field(repr=False)  # never shown, even in a traceback


def mark_queued(rows: Iterable[MailMessage]) -> None:
    """Emails just decided `processed`, or tried again by hand: their import is queued, with
    its count of tries started again (the caller commits)."""
    for row in rows:
        row.import_status = ImportStatus.QUEUED
        row.import_error = None
        row.import_attempts = 0


def retry_failed(user_id: uuid.UUID, account_id: uuid.UUID) -> list[uuid.UUID]:
    """Mark `queued` again the account's processed emails whose import failed for a reason
    worth another try (fewer than `MAX_IMPORT_ATTEMPTS` times), or stayed `queued` past
    `LOST_AFTER`; returns their ids, for the caller to queue (`tasks.queue_import`)."""
    now = dt.datetime.now(dt.UTC)
    with user_session(user_id) as db:
        rows = db.scalars(
            select(MailMessage)
            .where(
                MailMessage.connected_account_id == account_id,
                MailMessage.decision == Decision.PROCESSED,
                or_(
                    and_(
                        MailMessage.import_status == ImportStatus.FAILED,
                        or_(
                            MailMessage.import_error.is_(None),
                            MailMessage.import_error.not_in(FINAL),
                        ),
                        MailMessage.import_attempts < MAX_IMPORT_ATTEMPTS,
                    ),
                    and_(
                        MailMessage.import_status == ImportStatus.QUEUED,
                        MailMessage.updated_at < now - LOST_AFTER,
                    ),
                ),
            )
            .order_by(MailMessage.sent_at, MailMessage.id)
            .with_for_update(skip_locked=True)
        ).all()
        for row in rows:
            row.import_status = ImportStatus.QUEUED
            row.import_error = None
            row.updated_at = now  # a lost job is queued again once per LOST_AFTER
        ids = [row.id for row in rows]
        db.commit()
    if ids:
        log.info("Gmail import: trying %d emails again for account %s", len(ids), account_id)
    return ids


def mark_failed(user_id: uuid.UUID, message_ids: list[uuid.UUID], reason: str) -> None:
    """Emails whose import failed, unless already imported."""
    with user_session(user_id) as db:
        for message_id in message_ids:
            row = db.get(MailMessage, message_id, with_for_update=True)
            if row is not None and row.import_status != ImportStatus.DONE:
                row.import_status = ImportStatus.FAILED
                row.import_error = reason
        db.commit()


def _source_email(row: MailMessage) -> dict[str, Any]:
    return {
        "from_name": row.from_name,
        "from_email": row.from_email,
        "subject": row.subject,
        "sent_at": row.sent_at.isoformat() if row.sent_at else None,
    }


def _prepare(user_id: uuid.UUID, message_id: uuid.UUID, http: Http) -> _Work | None:
    """The work to import one email, or None when there is none: it isn't processed, it's already
    imported, or it can't be read now (then it's marked `failed`)."""
    with user_session(user_id) as db:
        row = db.get(MailMessage, message_id, with_for_update=True)
        if row is None or row.decision != Decision.PROCESSED:
            return None
        if row.import_status == ImportStatus.DONE:
            return None
        row.import_attempts += 1
        account = db.get(ConnectedAccount, row.connected_account_id)
        google = google_client(http)
        problem: str | None = None
        token = ""
        if account is None or account.status == ConnectionStatus.NEEDS_RECONNECT:
            problem = review.RECONNECT
        elif google is None:
            problem = review.NOT_CONFIGURED
        else:
            try:
                token = access_token(db, account, google)
            except NeedsReconnect:  # the account is marked and its user notified
                problem = review.RECONNECT
            except GoogleError as exc:
                log.warning("Gmail import: token refresh failed: message=%s: %s", message_id, exc)
                problem = review.GMAIL_FAILED
        if problem is not None or account is None:
            row.import_status = ImportStatus.FAILED
            row.import_error = problem
            db.commit()
            return None
        work = _Work(
            message_id=row.id,
            account_id=account.id,
            gmail_message_id=row.gmail_message_id,
            session_id=row.session_id,
            page=row.page_no,
            source_email=_source_email(row),
            is_statement=(row.ai_label or {}).get("kind") == STATEMENT_KIND,
            token=token,
        )
        db.commit()
        return work


def _is_candidate(attachment: Attachment, tables: bool) -> bool:
    if attachment.is_body_image:
        return False
    mime = attachment.mime_type.lower()
    name = attachment.filename.lower()
    if mime.startswith(_CANDIDATE_MIMES) or name.endswith(_CANDIDATE_EXTS):
        return True
    return tables and (mime.startswith(_TABLE_MIMES) or name.endswith(_TABLE_EXTS))


def _accepted(data: bytes, tables: bool) -> bool:
    """Whether the bytes are a PDF or an image, or (with `tables`) a CSV or Excel file."""
    if sniff(data[:32]) is not None:
        return True
    if not tables:
        return False
    found = detect(io.BytesIO(data))
    return found is not None and found.mime in TABLE_MIMES


def _data(gmail: GmailClient, message: Message, attachment: Attachment) -> bytes | None:
    if attachment.data is not None:
        return attachment.data
    if attachment.attachment_id is None:
        return None
    return gmail.get_attachment(
        message.gmail_message_id, attachment.attachment_id, MAX_ATTACHMENT_JSON_BYTES
    )


def _attachment_parts(gmail: GmailClient, message: Message, tables: bool) -> list[MailPart]:
    """Each PDF or image attachment, by its bytes, numbered as the review lists them; with
    `tables`, each CSV or Excel one too."""
    parts: list[MailPart] = []
    for index, attachment in enumerate(message.attachments):
        if not _is_candidate(attachment, tables) or attachment.size > MAX_FILE_BYTES:
            continue
        data = _data(gmail, message, attachment)
        if data is None or len(data) > MAX_FILE_BYTES or not _accepted(data, tables):
            continue
        name = clean_filename(attachment.filename or f"attachment-{index + 1}")
        parts.append(MailPart(name, data, index))
    return parts


def _rendered_part(gmail: GmailClient, message: Message, work: _Work) -> MailPart:
    images: dict[str, bytes] = {}
    for image in message.body_images[:MAX_BODY_IMAGES]:
        if image.content_id is None or image.size > review.MAX_PDF_CHECK_BYTES:
            continue
        data = _data(gmail, message, image)
        if data is not None:
            images[image.content_id] = data
    sent_at = work.source_email.get("sent_at")
    content = EmailContent(
        html=message.body_html,
        plain=message.body_plain,
        from_name=message.from_name,
        from_email=message.from_email,
        subject=message.subject,
        sent_at=dt.datetime.fromisoformat(sent_at) if sent_at else message.sent_at,
        images=images,
    )
    return MailPart(RENDERED_NAME, render_email(content), MAIL_BODY_PART)


def _read_parts(work: _Work, http: Http, redis_client: redis.Redis) -> list[MailPart]:
    budget = QuotaBudget(redis_client, work.account_id, sleep=review._sleep, clock=review._clock)
    gmail = GmailClient(http, work.token, budget, sleep=review._sleep)
    message = parse_message(gmail.get_message(work.gmail_message_id))
    parts = _attachment_parts(gmail, message, tables=work.is_statement)
    if parts:
        return parts
    if work.is_statement:
        raise NoStatement
    return [_rendered_part(gmail, message, work)]


def import_message(
    user_id: uuid.UUID,
    message_id: uuid.UUID,
    http: Http,
    redis_client: redis.Redis,
    storage: Storage,
) -> int:
    """Import one processed email; returns how many documents it stored now (0 when it was
    already imported, isn't processed, or failed)."""
    work = _prepare(user_id, message_id, http)
    if work is None:
        return 0
    try:
        parts = _read_parts(work, http, redis_client)
    except GoogleError as exc:
        if isinstance(exc, GmailRateLimited):
            reason = review.RATE_LIMITED
        else:
            reason = GONE if exc.status == 404 else review.GMAIL_FAILED
        log.warning("Gmail import failed: message=%s: %s", message_id, exc)
        mark_failed(user_id, [message_id], reason)
        return 0
    except RenderError:
        mark_failed(user_id, [message_id], RENDER_FAILED)
        return 0
    except NoStatement:
        log.info("Gmail import: message=%s is a statement email with nothing attached", message_id)
        mark_failed(user_id, [message_id], NO_STATEMENT)
        return 0

    with user_session(user_id) as db:
        row = db.get(MailMessage, message_id, with_for_update=True)
        if row is None or row.decision != Decision.PROCESSED:
            return 0
        if row.import_status == ImportStatus.DONE:  # another delivery finished first
            return 0
        row.import_status = ImportStatus.DONE
        row.imported_at = dt.datetime.now(dt.UTC)
        row.import_error = None
        source = MailSource(
            connected_account_id=work.account_id,
            mail_message_id=work.message_id,
            session_id=work.session_id,
            page=work.page,
            source_email=work.source_email,
        )
        results = store_mail_documents(db, storage, user_id, source, parts)  # commits
    stored = sum(1 for r in results if r.document_id is not None)
    log.info("Gmail email imported: message=%s documents=%d", message_id, stored)
    return stored


def import_messages(
    user_id: uuid.UUID,
    message_ids: list[uuid.UUID],
    http: Http,
    redis_client: redis.Redis,
    storage: Storage,
) -> None:
    """Import each email in turn; one that fails doesn't stop the others."""
    for message_id in message_ids:
        try:
            import_message(user_id, message_id, http, redis_client, storage)
        except Exception:
            log.exception("Gmail import failed: message=%s", message_id)
            mark_failed(user_id, [message_id], review.FAILED)

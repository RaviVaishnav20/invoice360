"""Uploaded documents: batches, documents, their pages and status events (S-3.1, §4, §16), and
merge suggestions between neighbouring documents of a batch (S-17.3).

All five are user-owned tables with row-level security: read and write them only through a
session scoped to the user (`UserDB` in endpoints, `user_session` in scripts and jobs).

Pages and events reference their document by `(document_id, user_id)`, and documents their batch
by `(batch_id, user_id)`, so a row can never point at another user's document or batch.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class DocumentStatus(StrEnum):
    """Architecture §4.2. Allowed changes and their events: `app.documents.states`."""

    QUEUED = "queued"
    PREPROCESSING = "preprocessing"
    QUALITY = "quality"
    TRIAGE = "triage"
    EXTRACTING = "extracting"
    VALIDATING = "validating"
    PROCESSED = "processed"
    NEEDS_REVIEW = "needs_review"
    NOT_A_BILL = "not_a_bill"
    UNCLEAR_IMAGE = "unclear_image"
    DUPLICATE = "duplicate"
    PASSWORD_NEEDED = "password_needed"  # noqa: S105 - a status, not a password
    FAILED = "failed"
    # Its pages were added to the document before it in its batch (S-17.3): see `merged_into`.
    MERGED = "merged"
    # Held before an AI stage because its user's AI budget is reached (S-33.2): see `paused_stage`.
    PAUSED = "paused"
    # Its pages hold several bills, each cut into a document of its own (S-34.11): see
    # `split_from` on its parts. Never counted.
    SPLIT = "split"


class SourceChannel(StrEnum):
    UPLOAD = "upload"
    SHARE = "share"  # Android share target (S-16.4)
    SHORTCUT = "shortcut"  # iOS Shortcut with an upload token (S-16.4)
    GMAIL = "gmail"  # an email the user chose to process on the review screen (S-32.1)


# `documents.mail_part` of an email rendered to a PDF, as opposed to one of its attachments.
MAIL_BODY_PART = -1


def _in(column: str, values: type[StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )


def _user_fk() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("users.id", ondelete="CASCADE"))


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class Batch(Base):
    """One upload request, or one page of a Gmail review (S-32.1: `mail_session_id` and
    `mail_page`). Counts by status are computed from its documents, not stored, so they can't
    drift."""

    __tablename__ = "batches"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_batches_id_user_id"),
        Index("ix_batches_user_id_created_at", "user_id", "created_at"),
        ForeignKeyConstraint(
            ["mail_session_id", "user_id"],
            ["mail_review_sessions.id", "mail_review_sessions.user_id"],
            name="fk_batches_mail_session_id_mail_review_sessions",
            ondelete="SET NULL (mail_session_id)",
        ),
        # One batch per page of a Gmail review (S-32.1).
        Index(
            "uq_batches_user_id_mail_session_id_mail_page",
            "user_id",
            "mail_session_id",
            "mail_page",
            unique=True,
            postgresql_where=text("mail_session_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    source_channel: Mapped[str] = mapped_column(String(32))
    # Files of this batch that were not stored: [{"filename": ..., "reason": ...}] (S-17.1).
    skipped: Mapped[list[dict[str, str]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), default=list
    )
    mail_session_id: Mapped[uuid.UUID | None] = mapped_column()
    mail_page: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created_at()


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_documents_id_user_id"),
        ForeignKeyConstraint(
            ["batch_id", "user_id"],
            ["batches.id", "batches.user_id"],
            name="fk_documents_batch_id_batches",
            ondelete="CASCADE",
        ),
        CheckConstraint(_in("status", DocumentStatus), name="status"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
        CheckConstraint("size_bytes >= 0", name="size_bytes"),
        CheckConstraint("page_count >= 0", name="page_count"),
        CheckConstraint(
            "duplicate_of IS NULL OR status = 'duplicate'", name="duplicate_of_only_for_duplicates"
        ),
        ForeignKeyConstraint(
            ["merged_into", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_documents_merged_into_documents",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "(status = 'merged') = (merged_into IS NOT NULL)", name="merged_into_only_for_merged"
        ),
        CheckConstraint("password_attempts BETWEEN 0 AND 5", name="password_attempts"),
        # A part cut from a document holding several bills (S-34.11). Deleted with it.
        ForeignKeyConstraint(
            ["split_from", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_documents_split_from_documents",
            ondelete="CASCADE",
        ),
        # A crop (S-34.12, `split_box`) holds one page and is never split again; a part cut by
        # page may be, when its page held several receipts.
        CheckConstraint(
            "(split_from IS NULL AND split_first_page IS NULL AND split_last_page IS NULL"
            " AND split_box IS NULL)"
            " OR (split_from IS NOT NULL AND split_first_page >= 1"
            " AND split_last_page >= split_first_page"
            " AND (split_box IS NULL"
            " OR (split_last_page = split_first_page AND status <> 'split')))",
            name="split_pages",
        ),
        # The same pages of one original make one part only, so a split run again adds none.
        # Crops are told apart by their box, which their id comes from.
        Index(
            "uq_documents_split_from_first_page",
            "split_from",
            "split_first_page",
            unique=True,
            postgresql_where=text("split_from IS NOT NULL AND split_box IS NULL"),
        ),
        # The AI stage a paused document waits before (S-33.2).
        CheckConstraint(
            "(status = 'paused') = (paused_stage IS NOT NULL)"
            " AND (paused_stage IS NULL OR paused_stage IN ('triage', 'extract'))",
            name="paused_stage",
        ),
        # What the user said the file is (S-34.21, `app.documents.kinds`); null is "Detect
        # automatically".
        CheckConstraint(
            "user_kind IN ('invoice', 'statement', 'investment', 'travel', 'contract', 'other')",
            name="user_kind",
        ),
        # A statement's account (S-25.1): always the same user's.
        ForeignKeyConstraint(
            ["account_id", "user_id"],
            ["accounts.id", "accounts.user_id"],
            name="fk_documents_account_id_accounts",
        ),
        Index("ix_documents_user_id_created_at", "user_id", "created_at"),
        Index("ix_documents_user_id_sha256", "user_id", "sha256"),
        Index("ix_documents_batch_id", "batch_id"),
        Index("ix_documents_batch_id_seq", "batch_id", "seq"),
        Index("ix_documents_merged_into", "merged_into"),
        Index("ix_documents_account_id", "account_id"),
        # The Gmail account it was imported from (S-30.3, filled from S-32.1). Disconnecting
        # deletes these documents or keeps them, unlinked.
        ForeignKeyConstraint(
            ["connected_account_id", "user_id"],
            ["connected_accounts.id", "connected_accounts.user_id"],
            name="fk_documents_connected_account_id_connected_accounts",
            ondelete="SET NULL (connected_account_id)",
        ),
        Index("ix_documents_connected_account_id", "connected_account_id"),
        # An invoice that may be the same as an earlier one (S-36.4). Kept null if that goes.
        ForeignKeyConstraint(
            ["possible_duplicate_of", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_documents_possible_duplicate_of_documents",
            ondelete="SET NULL (possible_duplicate_of)",
        ),
        # The email it was imported from (S-32.1): one document per part of an email, ever.
        ForeignKeyConstraint(
            ["mail_message_id", "user_id"],
            ["mail_messages.id", "mail_messages.user_id"],
            name="fk_documents_mail_message_id_mail_messages",
            ondelete="SET NULL (mail_message_id)",
        ),
        Index(
            "uq_documents_user_id_mail_message_id_mail_part",
            "user_id",
            "mail_message_id",
            "mail_part",
            unique=True,
            postgresql_where=text("mail_message_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    batch_id: Mapped[uuid.UUID | None] = mapped_column()
    source_channel: Mapped[str] = mapped_column(String(32))
    original_filename: Mapped[str] = mapped_column(String(255))
    mime: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    # SHA-256 of the file; for a combined document, of its files' hashes in page order.
    sha256: Mapped[str] = mapped_column(String(64))
    # Key of the file as uploaded; None for a combined document (its files are its pages).
    original_key: Mapped[str | None] = mapped_column(String(500))
    page_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[str] = mapped_column(
        String(32), default=DocumentStatus.QUEUED, server_default=DocumentStatus.QUEUED.value
    )
    doc_kind: Mapped[str | None] = mapped_column(String(32))
    # What the user said it is, on upload or with "Read again as…" (S-34.21); None is "Detect
    # automatically". Triage follows it (`app.documents.kinds`).
    user_kind: Mapped[str | None] = mapped_column(String(16))
    triage: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    quality: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # The extract stage's answer and how it was asked for (S-7.2). Document content: never log it.
    extraction: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    # Stage → provider for that stage's next run, set by "Reprocess with…" (S-8.3). The stage
    # takes it out when it runs, so it applies once.
    llm_override: Mapped[dict[str, str] | None] = mapped_column(JSONB)
    # The first upload of the same bytes, or of the same invoice in another form (a near-duplicate,
    # S-17.4). Kept null if that document is deleted.
    duplicate_of: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL")
    )
    # The earlier invoice this one may be the same as, when the near-duplicate check can't be sure
    # (S-36.4): it still counts, and its page asks. Cleared once the user answers.
    possible_duplicate_of: Mapped[uuid.UUID | None] = mapped_column()
    # Documents the user said this one is not a duplicate of (S-17.4): never marked so again.
    not_duplicate_of: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(Uuid), default=list, server_default="{}"
    )
    # The order documents were stored in: a batch is shown and merged in this order (S-17.3).
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=False))
    # The document this one's pages were added to (status `merged`, S-17.3). Deleted with it.
    merged_into: Mapped[uuid.UUID | None] = mapped_column()
    # On a part (S-34.11): the document it was cut from (status `split`) and the pages of it this
    # part holds, counted from 1.
    split_from: Mapped[uuid.UUID | None] = mapped_column()
    split_first_page: Mapped[int | None] = mapped_column(Integer)
    split_last_page: Mapped[int | None] = mapped_column(Integer)
    # On a crop (S-34.12): its box on that page, {left, top, right, bottom} in thousandths of the
    # page's width and height, with the paper's rotated `corners` when its outline was found.
    split_box: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # The boxes proposed for "Mark the receipts" while its receipts wait to be marked (S-34.12).
    receipt_boxes: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    # The AI stage it goes on from when its user is under budget again, while `paused` (S-33.2).
    paused_stage: Mapped[str | None] = mapped_column(String(32))
    # Passwords the user typed that didn't open it (S-24.3): at most five, 0 again once it opens
    # or its file is replaced.
    password_attempts: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    # The account a bank or card statement is for (S-25.1): matched, or added from the statement.
    account_id: Mapped[uuid.UUID | None] = mapped_column()
    connected_account_id: Mapped[uuid.UUID | None] = mapped_column()
    # The email it was imported from and which part of it (S-32.1): the attachment's index, or
    # `MAIL_BODY_PART` for the email itself rendered to a PDF. Unlinked when the account is
    # disconnected and its documents kept; `source_email` then still names the email.
    mail_message_id: Mapped[uuid.UUID | None] = mapped_column()
    mail_part: Mapped[int | None] = mapped_column(SmallInteger)
    # {from_name, from_email, subject, sent_at} of that email. Never shown to the admin.
    source_email: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class DocumentPage(Base):
    __tablename__ = "document_pages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_document_pages_document_id_documents",
            ondelete="CASCADE",
        ),
        UniqueConstraint("document_id", "page_no", name="uq_document_pages_document_id_page_no"),
        CheckConstraint("page_no >= 1", name="page_no"),
        CheckConstraint("pdf_kind IN ('digital', 'scanned')", name="pdf_kind"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    document_id: Mapped[uuid.UUID] = mapped_column()
    page_no: Mapped[int] = mapped_column(Integer)
    # The processed page image; before preprocessing, the uploaded file itself.
    file_key: Mapped[str] = mapped_column(String(500))
    # The uploaded file this page was made from (several pages can share one: PDF, tiles).
    source_key: Mapped[str] = mapped_column(String(500))
    mime: Mapped[str] = mapped_column(String(100))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    source_kind: Mapped[str | None] = mapped_column(String(32))
    # A PDF page's built-in text layer (None for images and pages without text). Document content:
    # never log it.
    text: Mapped[str | None] = mapped_column(Text)
    # PDF pages only: `digital` (enough text to rely on) or `scanned` (a picture of a page).
    pdf_kind: Mapped[str | None] = mapped_column(String(16))
    # A digital PDF page as markdown (S-34.24): text in reading order, tables with their column
    # headers. Read from instead of the image when `STATEMENT_TEXT_FIRST` is on. Never log it.
    markdown: Mapped[str | None] = mapped_column(Text)
    quality: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created_at()


class DocumentEvent(Base):
    __tablename__ = "document_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_document_events_document_id_documents",
            ondelete="CASCADE",
        ),
        Index("ix_document_events_document_id_at", "document_id", "at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    document_id: Mapped[uuid.UUID] = mapped_column()
    from_status: Mapped[str | None] = mapped_column(String(32))
    to_status: Mapped[str] = mapped_column(String(32))
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MergeSignal(StrEnum):
    """Why two neighbouring documents may be one invoice (S-17.3, `app.documents.merging`)."""

    STRONG = "strong"  # same merchant and the same invoice or order number
    WEAK = "weak"  # the first has no total, the next no header, and the merchants don't differ


class MergeState(StrEnum):
    SUGGESTED = "suggested"  # shown as "Merge?" in the batch
    MERGED = "merged"
    DISMISSED = "dismissed"  # never suggested again
    SPLIT = "split"  # merged, then split by the user: never merged again


class MergeSuggestion(Base):
    """Two neighbouring documents of a batch that may be one invoice, and what became of them.
    `first_id` comes before `second_id` in the batch. One row per pair."""

    __tablename__ = "merge_suggestions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["batch_id", "user_id"],
            ["batches.id", "batches.user_id"],
            name="fk_merge_suggestions_batch_id_batches",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["first_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_merge_suggestions_first_id_documents",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["second_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_merge_suggestions_second_id_documents",
            ondelete="CASCADE",
        ),
        UniqueConstraint("first_id", "second_id", name="uq_merge_suggestions_first_id_second_id"),
        CheckConstraint(_in("signal", MergeSignal), name="signal"),
        CheckConstraint(_in("state", MergeState), name="state"),
        CheckConstraint("first_id <> second_id", name="two"),
        Index("ix_merge_suggestions_batch_id", "batch_id"),
        Index("ix_merge_suggestions_second_id", "second_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    batch_id: Mapped[uuid.UUID] = mapped_column()
    first_id: Mapped[uuid.UUID] = mapped_column()
    second_id: Mapped[uuid.UUID] = mapped_column()
    signal: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

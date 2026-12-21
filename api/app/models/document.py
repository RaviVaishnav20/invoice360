"""Uploaded documents: batches, documents, their pages and status events (S-3.1, §4, §16).

All four are user-owned tables with row-level security: read and write them only through a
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
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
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


class SourceChannel(StrEnum):
    UPLOAD = "upload"
    SHARE = "share"  # Android share target (S-16.4)
    SHORTCUT = "shortcut"  # iOS Shortcut with an upload token (S-16.4)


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
    """One upload request (later: one Gmail import). Counts by status are computed from its
    documents, not stored, so they can't drift."""

    __tablename__ = "batches"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_batches_id_user_id"),
        Index("ix_batches_user_id_created_at", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    source_channel: Mapped[str] = mapped_column(String(32))
    # Files of this batch that were not stored: [{"filename": ..., "reason": ...}] (S-17.1).
    skipped: Mapped[list[dict[str, str]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), default=list
    )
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
        Index("ix_documents_user_id_created_at", "user_id", "created_at"),
        Index("ix_documents_user_id_sha256", "user_id", "sha256"),
        Index("ix_documents_batch_id", "batch_id"),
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
    triage: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    quality: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # The extract stage's answer and how it was asked for (S-7.2). Document content: never log it.
    extraction: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    # Stage → provider for that stage's next run, set by "Reprocess with…" (S-8.3). The stage
    # takes it out when it runs, so it applies once.
    llm_override: Mapped[dict[str, str] | None] = mapped_column(JSONB)
    # The first upload of the same bytes. Kept null if that document is deleted.
    duplicate_of: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL")
    )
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

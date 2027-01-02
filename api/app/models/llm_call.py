"""One row per AI call attempt: what it used and cost (S-4.3, architecture §14, §16).

Written by the router (`app.llm.router`) in its own transaction, so a row survives even when the
caller's work rolls back. `user_id` is NULL for system calls (work done for no user); row-level
security lets a scoped session see only its user's rows and an unscoped one only the system rows.

A document's calls keep their cost history when the document is deleted: only `document_id` is
cleared. Rows hold no prompt, output or document content, only names, counts and costs.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

# AI costs are fractions of a cent per call: six decimal places, not the two used for spending.
COST = Numeric(14, 6)


class LLMCallStatus(StrEnum):
    OK = "ok"
    ERROR = "error"  # the provider failed: HTTP error after retries, or unreachable
    REFUSED = "refused"
    INVALID_OUTPUT = "invalid_output"
    CONFIG_ERROR = "config_error"  # missing endpoint or key, bad arguments


class LLMCall(Base):
    __tablename__ = "llm_calls"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ok', 'error', 'refused', 'invalid_output', 'config_error')",
            name="status",
        ),
        CheckConstraint("provider IN ('claude', 'gpt', 'fake')", name="provider"),
        ForeignKeyConstraint(
            ["document_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_llm_calls_document_id_documents",
            ondelete="SET NULL (document_id)",
        ),
        Index("ix_llm_calls_user_id_created_at", "user_id", "created_at"),
        Index("ix_llm_calls_document_id", "document_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    document_id: Mapped[uuid.UUID | None]
    stage: Mapped[str] = mapped_column(String(32))
    provider: Mapped[str] = mapped_column(String(16))
    model: Mapped[str] = mapped_column(String(100))
    schema_name: Mapped[str] = mapped_column(String(64))
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    is_fallback: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    status: Mapped[str] = mapped_column(String(20))
    http_status: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(String(500))
    # The provider's own code for a failed call, e.g. `content_filter` (S-34.23). The only part of
    # the error the admin's cost page shows.
    error_code: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int | None] = mapped_column(Integer)  # unknown when the provider failed
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[int] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(COST)
    cost_aed: Mapped[Decimal | None] = mapped_column(COST)
    usd_aed_rate: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

"""Personal upload tokens for the iOS Shortcut (S-16.4, architecture §7, §16).

A user-owned table with row-level security. Only the SHA-256 of a token is stored; the token itself
is shown once, when it is made. A request carrying a token has no user yet, so it finds the owner
with `upload_token_owner(hash)` (migration 0028), a SECURITY DEFINER function that returns nothing
but the owner's id, and then reads the row in that user's own session. Revoking deletes the row.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class UploadToken(Base):
    __tablename__ = "upload_tokens"
    __table_args__ = (
        Index("ix_upload_tokens_token_hash", "token_hash", unique=True),
        Index("ix_upload_tokens_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    label: Mapped[str] = mapped_column(String(100))
    # SHA-256 hex of the token. Never the token itself.
    token_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

"""Saved statement passwords (S-24.2, architecture §9.2, §15).

A user-owned table with row-level security. The admin never sees it: there is no
`admin_spending_*` view of it and `app_admin` has no grant (§13).

- Each row is for one account (`account_id`) or one bank (`bank`), never both; one row per account
  and one per bank (case ignored).
- `encrypted_password` is a Fernet token made with `APP_ENCRYPTION_KEY` (`app.crypto`). It is
  decrypted only in memory, to open a PDF, and never returned by the API, logged or sent to an AI.
- `ask_every_time` rows keep no password: the user types it for each document (S-24.3).
- `last_used_at` is when a saved password last opened a document.
"""

import datetime as dt
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.invoice import _created_at, _user_fk, _uuid_pk


class DocumentPassword(Base):
    __tablename__ = "document_passwords"
    __table_args__ = (
        ForeignKeyConstraint(
            ["account_id", "user_id"],
            ["accounts.id", "accounts.user_id"],
            name="fk_document_passwords_account_id_accounts",
            ondelete="CASCADE",
        ),
        CheckConstraint("(account_id IS NULL) <> (bank IS NULL)", name="account_or_bank"),
        CheckConstraint(
            "ask_every_time = (encrypted_password IS NULL)", name="password_or_ask_every_time"
        ),
        Index("uq_document_passwords_user_account", "user_id", "account_id", unique=True),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    account_id: Mapped[uuid.UUID | None] = mapped_column()
    bank: Mapped[str | None] = mapped_column(String(100))
    encrypted_password: Mapped[str | None] = mapped_column(Text)
    hint: Mapped[str | None] = mapped_column(String(100))
    ask_every_time: Mapped[bool] = mapped_column(Boolean, default=False)
    last_used_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    def __repr__(self) -> str:  # never shows the token, even in a traceback
        return f"DocumentPassword(id={self.id!s}, account_id={self.account_id!s})"


# One row per user and bank, case ignored (rows for an account have no bank).
Index(
    "uq_document_passwords_user_bank",
    DocumentPassword.user_id,
    func.lower(DocumentPassword.bank),
    unique=True,
    postgresql_where=DocumentPassword.bank.isnot(None),
)

"""Connected Google accounts for Gmail import (S-30.2, architecture §8.2, §13, §15).

A user-owned table with row-level security. The admin never sees it: there is no
`admin_spending_*` view of it and `app_admin` has no grant (§13).

- One row per Google account a user connected; a user may connect several. The same address
  twice (case ignored) updates the row.
- `encrypted_refresh_token` is a Fernet token made with `APP_ENCRYPTION_KEY` (`app.crypto`). It is
  decrypted only in memory, to call Google, and never returned by the API, logged or sent to an AI.
- `status` is `connected`, or `needs_reconnect` once Google refuses the token (S-30.3).
- `last_sync_at` is when sync last caught up with the account's Gmail, and `history_id` the mailbox
  position the next sync reads from (S-32.3, `app.google.sync`). Reconnecting keeps both, so sync
  continues from where it was. `sync_status` (`ok`, `failed`) and `sync_error` (a message to show)
  say how the last sync went.
- Documents imported from the account point to it (`documents.connected_account_id`). Deleting the
  row (disconnect, S-30.3) unlinks the documents that are kept.
"""

import datetime as dt
import enum
import uuid

from sqlalchemy import CheckConstraint, DateTime, Index, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.invoice import _created_at, _user_fk, _uuid_pk


class ConnectionStatus(enum.StrEnum):
    CONNECTED = "connected"
    NEEDS_RECONNECT = "needs_reconnect"


class SyncStatus(enum.StrEnum):
    OK = "ok"
    FAILED = "failed"


class ConnectedProvider(enum.StrEnum):
    GOOGLE = "google"


def _in(column: str, values: type[enum.StrEnum]) -> str:
    listed = ", ".join(f"'{v.value}'" for v in values)
    return f"{column} IN ({listed})"


class ConnectedAccount(Base):
    __tablename__ = "connected_accounts"
    __table_args__ = (
        CheckConstraint(_in("status", ConnectionStatus), name="status"),
        CheckConstraint(_in("provider", ConnectedProvider), name="provider"),
        CheckConstraint(
            f"sync_status IS NULL OR {_in('sync_status', SyncStatus)}", name="sync_status"
        ),
        UniqueConstraint("id", "user_id", name="uq_connected_accounts_id_user_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    provider: Mapped[str] = mapped_column(String(16), default=ConnectedProvider.GOOGLE)
    email: Mapped[str] = mapped_column(String(320))
    encrypted_refresh_token: Mapped[str] = mapped_column(Text)
    scopes: Mapped[str] = mapped_column(Text)  # as Google granted them, space separated
    status: Mapped[str] = mapped_column(String(16), default=ConnectionStatus.CONNECTED)
    connected_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_sync_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    history_id: Mapped[str | None] = mapped_column(String(32))
    sync_status: Mapped[str | None] = mapped_column(String(16))
    sync_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    def __repr__(self) -> str:  # never shows the token, even in a traceback
        return f"ConnectedAccount(id={self.id!s}, provider={self.provider}, status={self.status})"


# One row per user, provider and address, case ignored.
Index(
    "uq_connected_accounts_user_email",
    ConnectedAccount.user_id,
    ConnectedAccount.provider,
    func.lower(ConnectedAccount.email),
    unique=True,
)

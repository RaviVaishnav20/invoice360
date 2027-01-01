"""Gmail review: search sessions and the emails they found (S-31.1, architecture §8.3, §13, §16).

User-owned tables with row-level security. The admin never sees them: there is no
`admin_spending_*` view of them and `app_admin` has no grant (§13).

- `mail_review_sessions`: one search of one connected account: the preset, the date range, Gmail's
  query built from them, how many pages of 50 have been fetched (`page_no`), the token for the next
  page (NULL once there are no more) and Gmail's estimate of the result count. `status` is
  `loading` while a page is being fetched, then `ready` or `failed` (with a message to show).
  `kind` is `search`, or `sync` for the one session per account that holds what ongoing sync found
  (S-32.3, `app.google.sync`), a page per sync run; the review screen's newest search ignores it.
- `mail_messages`: one email of a connected account, as the review screen shows it: sender,
  subject, date, preview text and attachments (name, type, size, PDF encrypted or not). Unique per
  account and Gmail id, so listing it again updates the row; it then belongs to the latest session
  and page that listed it (`page_position` keeps Gmail's order). `body_text` is the email's text,
  kept only until the user decides about the email (S-31.5 clears it). `ai_label` is the AI quick
  read and `ticked` the default tick from it (S-31.2, `app.google.label`); the session's
  `label_status` says whether the quick read of its latest page is `pending`, `done` or `failed`.
  `group_key` (the order number or PNR, cleaned) and `markers` (`already_imported`,
  `matches_invoice`, `pays_invoice`) come with the quick read (S-31.3, `app.google.grouping`).
  `decision` (`processed` or `skipped`), `decided_at` and `decided_by` (`user`, or `sender_rule`
  for an email an "Always skip" rule skipped) come from the review screen's actions (S-31.5).
  `import_status` (`queued`, `done`, `failed`), `imported_at` and `import_error` follow a
  processed email's import into documents (S-32.1, `app.google.importing`); `import_attempts`
  counts its tries since the user last asked, for the sync's retries (REVIEW H3).
  `current_page` is the page of the search the user is looking at; `page_no` can be one ahead,
  loaded in the background, and `failed_label_pages` lists the pages whose quick read failed
  (S-31.5).
- `sender_rules` (S-31.5): a sender the user always skips or always processes, by address (lower
  case). Its rule is applied as each page is saved, and right away to undecided emails when set.

Disconnecting the account deletes its sessions and emails (cascade).
"""

import datetime as dt
import enum
import uuid
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.connected_account import _in
from app.models.invoice import _created_at, _user_fk, _uuid_pk


class ReviewStatus(enum.StrEnum):
    LOADING = "loading"
    READY = "ready"
    FAILED = "failed"


class SessionKind(enum.StrEnum):
    SEARCH = "search"
    SYNC = "sync"


class Decision(enum.StrEnum):
    PROCESSED = "processed"
    SKIPPED = "skipped"


class DecidedBy(enum.StrEnum):
    USER = "user"
    SENDER_RULE = "sender_rule"


class SenderRuleKind(enum.StrEnum):
    ALWAYS_PROCESS = "always_process"
    ALWAYS_SKIP = "always_skip"


class ImportStatus(enum.StrEnum):
    """Turning a processed email into documents (S-32.1, `app.google.importing`)."""

    QUEUED = "queued"
    DONE = "done"
    FAILED = "failed"


class LabelStatus(enum.StrEnum):
    PENDING = "pending"
    DONE = "done"
    FAILED = "failed"


def _updated_at() -> Mapped[dt.datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class MailReviewSession(Base):
    __tablename__ = "mail_review_sessions"
    __table_args__ = (
        CheckConstraint(_in("status", ReviewStatus), name="status"),
        CheckConstraint(_in("label_status", LabelStatus), name="label_status"),
        CheckConstraint(_in("kind", SessionKind), name="kind"),
        CheckConstraint("page_no >= 0", name="page_no"),
        CheckConstraint("current_page >= 1", name="current_page"),
        ForeignKeyConstraint(
            ["connected_account_id", "user_id"],
            ["connected_accounts.id", "connected_accounts.user_id"],
            name="fk_mail_review_sessions_connected_account_id_connected_accounts",
            ondelete="CASCADE",
        ),
        UniqueConstraint("id", "user_id", name="uq_mail_review_sessions_id_user_id"),
        Index("ix_mail_review_sessions_connected_account_id", "connected_account_id"),
        Index(
            "uq_mail_review_sessions_sync_account",
            "user_id",
            "connected_account_id",
            unique=True,
            postgresql_where=text("kind = 'sync'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    connected_account_id: Mapped[uuid.UUID] = mapped_column()
    kind: Mapped[str] = mapped_column(
        String(16), default=SessionKind.SEARCH, server_default=SessionKind.SEARCH.value
    )
    preset: Mapped[str] = mapped_column(String(32))
    date_range: Mapped[str] = mapped_column(String(16))
    query: Mapped[str] = mapped_column(Text)
    page_no: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    current_page: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    next_page_token: Mapped[str | None] = mapped_column(Text)
    estimate: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default=ReviewStatus.LOADING)
    error: Mapped[str | None] = mapped_column(Text)
    label_status: Mapped[str | None] = mapped_column(String(16))
    # Pages whose quick read failed, so an older page in view still says so (S-31.5).
    failed_label_pages: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), default=list, server_default=text("'{}'")
    )
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = _updated_at()

    @property
    def has_more(self) -> bool:
        return self.page_no == 0 or self.next_page_token is not None

    def __repr__(self) -> str:  # never shows the query
        return f"MailReviewSession(id={self.id!s}, page_no={self.page_no}, status={self.status})"


class MailMessage(Base):
    __tablename__ = "mail_messages"
    __table_args__ = (
        CheckConstraint(f"decision IS NULL OR {_in('decision', Decision)}", name="decision"),
        CheckConstraint(f"decided_by IS NULL OR {_in('decided_by', DecidedBy)}", name="decided_by"),
        CheckConstraint(
            f"import_status IS NULL OR {_in('import_status', ImportStatus)}", name="import_status"
        ),
        ForeignKeyConstraint(
            ["connected_account_id", "user_id"],
            ["connected_accounts.id", "connected_accounts.user_id"],
            name="fk_mail_messages_connected_account_id_connected_accounts",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["session_id", "user_id"],
            ["mail_review_sessions.id", "mail_review_sessions.user_id"],
            name="fk_mail_messages_session_id_mail_review_sessions",
            ondelete="SET NULL (session_id)",
        ),
        UniqueConstraint(
            "user_id",
            "connected_account_id",
            "gmail_message_id",
            name="uq_mail_messages_user_id_connected_account_id_gmail_message_id",
        ),
        UniqueConstraint("id", "user_id", name="uq_mail_messages_id_user_id"),
        Index("ix_mail_messages_session_id_page_no", "session_id", "page_no", "page_position"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    connected_account_id: Mapped[uuid.UUID] = mapped_column()
    session_id: Mapped[uuid.UUID | None] = mapped_column()
    page_no: Mapped[int | None] = mapped_column(Integer)
    page_position: Mapped[int | None] = mapped_column(Integer)
    gmail_message_id: Mapped[str] = mapped_column(String(64))
    thread_id: Mapped[str] = mapped_column(String(64))
    from_name: Mapped[str | None] = mapped_column(String(255))
    from_email: Mapped[str | None] = mapped_column(String(320))
    subject: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    snippet: Mapped[str | None] = mapped_column(Text)
    # [{filename, mime_type, size, attachment_id, encrypted}]
    attachments: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    body_text: Mapped[str | None] = mapped_column(Text)
    ai_label: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    ticked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # S-36.7: Gmail's own Authentication-Results showed DMARC pass for the From domain. Only
    # then does an always-process rule apply.
    sender_verified: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    group_key: Mapped[str | None] = mapped_column(String(128))
    markers: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), default=list, server_default=text("'{}'")
    )
    decision: Mapped[str | None] = mapped_column(String(32))
    decided_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(String(16))
    # S-32.1: a processed email's import into documents, and a short reason when it failed.
    import_status: Mapped[str | None] = mapped_column(String(16))
    imported_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    import_error: Mapped[str | None] = mapped_column(Text)
    # REVIEW H3: tries since the user last asked; the sync retries a failed import up to a limit.
    import_attempts: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = _updated_at()

    def __repr__(self) -> str:  # never shows the sender, subject or body
        return f"MailMessage(id={self.id!s}, gmail_message_id={self.gmail_message_id})"


class SenderRule(Base):
    __tablename__ = "sender_rules"
    __table_args__ = (
        CheckConstraint(_in("rule", SenderRuleKind), name="rule"),
        CheckConstraint("sender = lower(sender)", name="sender_lower"),
        UniqueConstraint("user_id", "sender", name="uq_sender_rules_user_id_sender"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    sender: Mapped[str] = mapped_column(String(320))
    rule: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = _updated_at()

    def __repr__(self) -> str:  # never shows the sender
        return f"SenderRule(id={self.id!s}, rule={self.rule})"

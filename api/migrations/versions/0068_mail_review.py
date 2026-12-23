"""Gmail review sessions and emails (S-31.1, architecture §8.3, §13, §16).

- `mail_review_sessions` (per user, row-level security): one search of a connected account: preset,
  date range, Gmail query, pages fetched, the next page's token, Gmail's estimate and a status
  (`loading`, `ready`, `failed`).
- `mail_messages` (per user, row-level security): one email per account and Gmail id, with its
  sender, subject, date, preview, attachments and its text body until it's decided. The columns for
  AI labels, grouping and decisions are filled by S-31.2 to S-31.5.
- Both go when the connected account is deleted. No `admin_spending_*` view and no grant to
  `app_admin`: the admin never sees emails.

Revision ID: 0068
Revises: 0067
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0068"
down_revision: str | None = "0067"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column]:  # type: ignore[type-arg]
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "mail_review_sessions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("connected_account_id", sa.Uuid(), nullable=False),
        sa.Column("preset", sa.String(32), nullable=False),
        sa.Column("date_range", sa.String(16), nullable=False),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("page_no", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("next_page_token", sa.Text(), nullable=True),
        sa.Column("estimate", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "status IN ('loading', 'ready', 'failed')",
            name=op.f("ck_mail_review_sessions_status"),
        ),
        sa.CheckConstraint("page_no >= 0", name=op.f("ck_mail_review_sessions_page_no")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_mail_review_sessions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["connected_account_id", "user_id"],
            ["connected_accounts.id", "connected_accounts.user_id"],
            name="fk_mail_review_sessions_connected_account_id_connected_accounts",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mail_review_sessions")),
        sa.UniqueConstraint("id", "user_id", name="uq_mail_review_sessions_id_user_id"),
    )
    op.create_index(
        "ix_mail_review_sessions_connected_account_id",
        "mail_review_sessions",
        ["connected_account_id"],
    )
    grant_app_user("mail_review_sessions")
    enable_user_rls("mail_review_sessions")

    op.create_table(
        "mail_messages",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("connected_account_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=True),
        sa.Column("page_no", sa.Integer(), nullable=True),
        sa.Column("page_position", sa.Integer(), nullable=True),
        sa.Column("gmail_message_id", sa.String(64), nullable=False),
        sa.Column("thread_id", sa.String(64), nullable=False),
        sa.Column("from_name", sa.String(255), nullable=True),
        sa.Column("from_email", sa.String(320), nullable=True),
        sa.Column("subject", sa.Text(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("snippet", sa.Text(), nullable=True),
        sa.Column(
            "attachments",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("body_text", sa.Text(), nullable=True),
        sa.Column("ai_label", postgresql.JSONB(), nullable=True),
        sa.Column("group_key", sa.String(128), nullable=True),
        sa.Column("decision", sa.String(32), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_mail_messages_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["connected_account_id", "user_id"],
            ["connected_accounts.id", "connected_accounts.user_id"],
            name="fk_mail_messages_connected_account_id_connected_accounts",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["session_id", "user_id"],
            ["mail_review_sessions.id", "mail_review_sessions.user_id"],
            name="fk_mail_messages_session_id_mail_review_sessions",
            ondelete="SET NULL (session_id)",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mail_messages")),
        sa.UniqueConstraint(
            "user_id",
            "connected_account_id",
            "gmail_message_id",
            name="uq_mail_messages_user_id_connected_account_id_gmail_message_id",
        ),
    )
    op.create_index(
        "ix_mail_messages_session_id_page_no",
        "mail_messages",
        ["session_id", "page_no", "page_position"],
    )
    grant_app_user("mail_messages")
    enable_user_rls("mail_messages")


def downgrade() -> None:
    disable_user_rls("mail_messages")
    revoke_app_user("mail_messages")
    op.drop_table("mail_messages")
    disable_user_rls("mail_review_sessions")
    revoke_app_user("mail_review_sessions")
    op.drop_table("mail_review_sessions")

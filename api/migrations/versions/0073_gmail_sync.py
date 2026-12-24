"""Ongoing Gmail sync (S-32.3, architecture §8.4, §16).

- `connected_accounts.history_id`: Gmail's mailbox position the next sync reads from
  (`history.list`); `sync_status` (`ok`, `failed`) and `sync_error` say how the last sync went.
- `mail_review_sessions.kind`: `search` for a search the user started, `sync` for the one session
  per account that holds the emails sync found, a page per sync run.

Both tables already have row-level security; no new grants.

Revision ID: 0073
Revises: 0072
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0073"
down_revision: str | None = "0072"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("connected_accounts", sa.Column("history_id", sa.String(32), nullable=True))
    op.add_column("connected_accounts", sa.Column("sync_status", sa.String(16), nullable=True))
    op.add_column("connected_accounts", sa.Column("sync_error", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_connected_accounts_sync_status"),
        "connected_accounts",
        "sync_status IS NULL OR sync_status IN ('ok', 'failed')",
    )

    op.add_column(
        "mail_review_sessions",
        sa.Column("kind", sa.String(16), nullable=False, server_default="search"),
    )
    op.create_check_constraint(
        op.f("ck_mail_review_sessions_kind"),
        "mail_review_sessions",
        "kind IN ('search', 'sync')",
    )
    op.create_index(
        "uq_mail_review_sessions_sync_account",
        "mail_review_sessions",
        ["user_id", "connected_account_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'sync'"),
    )


def downgrade() -> None:
    op.drop_index("uq_mail_review_sessions_sync_account", table_name="mail_review_sessions")
    op.drop_constraint(op.f("ck_mail_review_sessions_kind"), "mail_review_sessions", type_="check")
    op.drop_column("mail_review_sessions", "kind")
    op.drop_constraint(
        op.f("ck_connected_accounts_sync_status"), "connected_accounts", type_="check"
    )
    op.drop_column("connected_accounts", "sync_error")
    op.drop_column("connected_accounts", "sync_status")
    op.drop_column("connected_accounts", "history_id")

"""Connected Google accounts (S-30.2, architecture §8.2, §13, §15).

- `connected_accounts` (per user, row-level security): the Google account's address, its refresh
  token encrypted with `APP_ENCRYPTION_KEY`, the scopes granted, a status (`connected` or
  `needs_reconnect`), when it was connected and when Gmail was last read. One row per user and
  address (case ignored); a user may connect several.
- No `admin_spending_*` view and no grant to `app_admin`: the admin never sees connected accounts.

Revision ID: 0066
Revises: 0065
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0066"
down_revision: str | None = "0065"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "connected_accounts",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("encrypted_refresh_token", sa.Text(), nullable=False),
        sa.Column("scopes", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column(
            "connected_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("last_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('connected', 'needs_reconnect')",
            name=op.f("ck_connected_accounts_status"),
        ),
        sa.CheckConstraint("provider IN ('google')", name=op.f("ck_connected_accounts_provider")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_connected_accounts_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_connected_accounts")),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_connected_accounts_user_email "
        "ON connected_accounts (user_id, provider, lower(email))"
    )
    grant_app_user("connected_accounts")
    enable_user_rls("connected_accounts")


def downgrade() -> None:
    disable_user_rls("connected_accounts")
    revoke_app_user("connected_accounts")
    op.drop_table("connected_accounts")

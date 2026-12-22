"""Accounts and cards (S-24.1, architecture §9.1, §13).

- `accounts` (per user, row-level security): bank, country, type, last 4 digits (never more; a
  wallet may have none), currency, nickname, card member, statement type key and status (active or
  archived). Unique per user, bank (case ignored), type and last 4.
- No `admin_spending_*` view and no grant to `app_admin`: accounts are never shown to an admin.

Revision ID: 0046
Revises: 0045
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("bank", sa.String(100), nullable=False),
        sa.Column("country", sa.String(2), nullable=False),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("last4", sa.String(4), nullable=True),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("nickname", sa.String(100), nullable=True),
        sa.Column("card_member", sa.String(100), nullable=True),
        sa.Column("type_key", sa.String(100), nullable=True),
        sa.Column("status", sa.String(16), server_default="active", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "type IN ('savings', 'current', 'credit_card', 'debit_card', 'wallet')",
            name=op.f("ck_accounts_type"),
        ),
        sa.CheckConstraint("status IN ('active', 'archived')", name=op.f("ck_accounts_status")),
        sa.CheckConstraint("last4 ~ '^[0-9]{4}$'", name=op.f("ck_accounts_last4")),
        sa.CheckConstraint(
            "last4 IS NOT NULL OR type = 'wallet'", name=op.f("ck_accounts_last4_required")
        ),
        sa.CheckConstraint("country ~ '^[A-Z]{2}$'", name=op.f("ck_accounts_country")),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_accounts_currency")),
        sa.CheckConstraint(
            "card_member IS NULL OR type IN ('credit_card', 'debit_card')",
            name=op.f("ck_accounts_card_member"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_accounts_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_accounts")),
        # Lets statements and transactions (M6) refer to an account of the same user.
        sa.UniqueConstraint("id", "user_id", name="uq_accounts_id_user_id"),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_accounts_user_bank_type_last4 "
        "ON accounts (user_id, lower(bank), type, coalesce(last4, ''))"
    )
    grant_app_user("accounts")
    enable_user_rls("accounts")


def downgrade() -> None:
    disable_user_rls("accounts")
    revoke_app_user("accounts")
    op.drop_table("accounts")

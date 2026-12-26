"""Accounts merged into another (S-34.18).

- `account_aliases` (per user, row-level security): the bank, kind and last 4 of an account that
  was merged into `account_id`, so a later statement of the merged account is matched to the kept
  one instead of adding it again. Deleted with its account. No `admin_spending_*` view and no
  grant to `app_admin`: accounts are never shown to an admin.

Revision ID: 0083
Revises: 0082
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0083"
down_revision: str | None = "0082"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "account_aliases",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("bank", sa.String(100), nullable=False),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("last4", sa.String(4), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "type IN ('savings', 'current', 'credit_card', 'debit_card', 'wallet')",
            name=op.f("ck_account_aliases_type"),
        ),
        sa.CheckConstraint("last4 ~ '^[0-9]{4}$'", name=op.f("ck_account_aliases_last4")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_account_aliases_user_id_users"),
            ondelete="CASCADE",
        ),
        # The account must be the same user's; its aliases go with it.
        sa.ForeignKeyConstraint(
            ["account_id", "user_id"],
            ["accounts.id", "accounts.user_id"],
            name="fk_account_aliases_account_id_accounts",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_account_aliases")),
    )
    op.create_index("ix_account_aliases_account_id", "account_aliases", ["account_id"])
    op.execute(
        "CREATE UNIQUE INDEX uq_account_aliases_user_bank_type_last4 "
        "ON account_aliases (user_id, lower(bank), type, last4)"
    )
    grant_app_user("account_aliases")
    enable_user_rls("account_aliases")


def downgrade() -> None:
    disable_user_rls("account_aliases")
    revoke_app_user("account_aliases")
    op.drop_table("account_aliases")

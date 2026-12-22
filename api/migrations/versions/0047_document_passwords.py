"""Saved statement passwords (S-24.2, architecture §9.2, §13, §15).

- `document_passwords` (per user, row-level security): one account or one bank, the password
  encrypted with `APP_ENCRYPTION_KEY` (or none when the user is asked every time), a hint and when
  it last opened a document. One row per account and one per bank (case ignored).
- No `admin_spending_*` view and no grant to `app_admin`: passwords are never shown to an admin.

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "document_passwords",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=True),
        sa.Column("bank", sa.String(100), nullable=True),
        sa.Column("encrypted_password", sa.Text(), nullable=True),
        sa.Column("hint", sa.String(100), nullable=True),
        sa.Column("ask_every_time", sa.Boolean(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "(account_id IS NULL) <> (bank IS NULL)",
            name=op.f("ck_document_passwords_account_or_bank"),
        ),
        sa.CheckConstraint(
            "ask_every_time = (encrypted_password IS NULL)",
            name=op.f("ck_document_passwords_password_or_ask_every_time"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_document_passwords_user_id_users"),
            ondelete="CASCADE",
        ),
        # The account must be the same user's; its password goes with it.
        sa.ForeignKeyConstraint(
            ["account_id", "user_id"],
            ["accounts.id", "accounts.user_id"],
            name="fk_document_passwords_account_id_accounts",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_passwords")),
    )
    op.create_index(
        "uq_document_passwords_user_account",
        "document_passwords",
        ["user_id", "account_id"],
        unique=True,
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_document_passwords_user_bank "
        "ON document_passwords (user_id, lower(bank)) WHERE bank IS NOT NULL"
    )
    grant_app_user("document_passwords")
    enable_user_rls("document_passwords")


def downgrade() -> None:
    disable_user_rls("document_passwords")
    revoke_app_user("document_passwords")
    op.drop_table("document_passwords")

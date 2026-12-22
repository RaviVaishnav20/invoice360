"""The account a statement is for (S-25.1, architecture §9.1).

- `documents.account_id`: set by the statement route when a bank or card statement is matched to
  one of the user's accounts, or adds one. Null for every other document. The account must be the
  same user's (composite foreign key). Accounts are archived, never deleted, so the link holds.

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("account_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_documents_account_id_accounts",
        "documents",
        "accounts",
        ["account_id", "user_id"],
        ["id", "user_id"],
    )
    op.create_index("ix_documents_account_id", "documents", ["account_id"])


def downgrade() -> None:
    op.drop_index("ix_documents_account_id", table_name="documents")
    op.drop_constraint("fk_documents_account_id_accounts", "documents", type_="foreignkey")
    op.drop_column("documents", "account_id")

"""The Gmail account a document was imported from (S-30.3, architecture §8.2).

- `documents.connected_account_id`: the connected Google account a document came from. Filled by
  Gmail processing (S-32.1); null for every other document. The account must be the same user's
  (composite foreign key on `connected_accounts (id, user_id)`). Disconnecting an account deletes
  its documents or keeps them: deleting the account then sets only this column to null.

Revision ID: 0067
Revises: 0066
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0067"
down_revision: str | None = "0066"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_connected_accounts_id_user_id", "connected_accounts", ["id", "user_id"]
    )
    op.add_column("documents", sa.Column("connected_account_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_documents_connected_account_id_connected_accounts",
        "documents",
        "connected_accounts",
        ["connected_account_id", "user_id"],
        ["id", "user_id"],
        ondelete="SET NULL (connected_account_id)",
    )
    op.create_index("ix_documents_connected_account_id", "documents", ["connected_account_id"])


def downgrade() -> None:
    op.drop_index("ix_documents_connected_account_id", table_name="documents")
    op.drop_constraint(
        "fk_documents_connected_account_id_connected_accounts", "documents", type_="foreignkey"
    )
    op.drop_column("documents", "connected_account_id")
    op.drop_constraint("uq_connected_accounts_id_user_id", "connected_accounts", type_="unique")

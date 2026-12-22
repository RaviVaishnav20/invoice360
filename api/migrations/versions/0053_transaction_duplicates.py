"""Transactions repeated across statements (S-25.5, architecture §9.3, §16).

- `transactions.duplicate_of_id`: the row on an earlier statement of the account that already
  printed this transaction. Same user only (composite key); deleting the original clears the link
  and nothing else. The table already has row-level security and no `app_admin` grant.

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0053"
down_revision: str | None = "0052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("transactions", sa.Column("duplicate_of_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_transactions_duplicate_of_id_transactions",
        "transactions",
        "transactions",
        ["duplicate_of_id", "user_id"],
        ["id", "user_id"],
        ondelete="SET NULL (duplicate_of_id)",
    )
    op.create_check_constraint(
        op.f("ck_transactions_duplicate_of"), "transactions", "duplicate_of_id <> id"
    )
    op.create_index("ix_transactions_duplicate_of_id", "transactions", ["duplicate_of_id"])


def downgrade() -> None:
    op.drop_index("ix_transactions_duplicate_of_id", table_name="transactions")
    op.drop_constraint(op.f("ck_transactions_duplicate_of"), "transactions", type_="check")
    op.drop_constraint(
        "fk_transactions_duplicate_of_id_transactions", "transactions", type_="foreignkey"
    )
    op.drop_column("transactions", "duplicate_of_id")

"""Duplicates and repeats that don't remove real spending (S-36.4, architecture §9.3).

- `documents.possible_duplicate_of`: an invoice that may be the same as an earlier one (same
  merchant, day and total, but no invoice numbers or line items to be sure). It still counts; its
  page asks whether it is a duplicate. Kept null when that document is deleted.
- `transactions.not_repeat`: the user said this statement row is a transaction of its own ("Not a
  repeat"), so the overlap check never marks it as repeating an earlier statement's row.
- `admin_spending_documents.near_duplicate` also counts a possible duplicate, so the Overview's
  "possible duplicates" alert is the same in "view as". The column keeps its name and type, as
  `CREATE OR REPLACE VIEW` requires, and the admin still sees no document content (§13).

Revision ID: 0091
Revises: 0090
Create Date: 2026-12-31
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0091"
down_revision: str | None = "0090"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FK = "fk_documents_possible_duplicate_of_documents"

_DOCUMENTS = """
    SELECT d.id, d.user_id, d.status, d.created_at,
           ((d.status = 'duplicate' OR (
               d.possible_duplicate_of IS NOT NULL
               AND d.status IN ('processed', 'needs_review')
           )) AND EXISTS (
               SELECT 1 FROM invoices i WHERE i.document_id = d.id AND i.user_id = d.user_id
           )) AS near_duplicate
    FROM documents d
"""
_DOCUMENTS_0031 = """
    SELECT d.id, d.user_id, d.status, d.created_at,
           (d.status = 'duplicate' AND EXISTS (
               SELECT 1 FROM invoices i WHERE i.document_id = d.id AND i.user_id = d.user_id
           )) AS near_duplicate
    FROM documents d
"""


def upgrade() -> None:
    op.add_column("documents", sa.Column("possible_duplicate_of", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        FK,
        "documents",
        "documents",
        ["possible_duplicate_of", "user_id"],
        ["id", "user_id"],
        ondelete="SET NULL (possible_duplicate_of)",
    )
    op.add_column(
        "transactions",
        sa.Column("not_repeat", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_documents AS {_DOCUMENTS}")


def downgrade() -> None:
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_documents AS {_DOCUMENTS_0031}")
    op.drop_column("transactions", "not_repeat")
    op.drop_constraint(FK, "documents", type_="foreignkey")
    op.drop_column("documents", "possible_duplicate_of")

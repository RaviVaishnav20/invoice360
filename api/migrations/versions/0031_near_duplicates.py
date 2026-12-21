"""Near-duplicates (S-17.4, §4.1 stage 8).

- `documents.not_duplicate_of`: the documents the user said this one is not a duplicate of
  ("Not a duplicate"). Such a pair is never marked as duplicates again.
- `admin_spending_documents` gains `near_duplicate`: a `duplicate` document that has an invoice
  (found by the near-duplicate check), not an exact re-upload. The Overview's "possible
  duplicates" alert counts these, in "view as" too. New columns go at the end, as
  `CREATE OR REPLACE VIEW` requires.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.config import APP_ADMIN_ROLE

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DOCUMENTS = """
    SELECT d.id, d.user_id, d.status, d.created_at,
           (d.status = 'duplicate' AND EXISTS (
               SELECT 1 FROM invoices i WHERE i.document_id = d.id AND i.user_id = d.user_id
           )) AS near_duplicate
    FROM documents d
"""
_DOCUMENTS_0026 = """
    SELECT d.id, d.user_id, d.status, d.created_at
    FROM documents d
"""


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column(
            "not_duplicate_of",
            postgresql.ARRAY(sa.Uuid()),
            server_default="{}",
            nullable=False,
        ),
    )
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_documents AS {_DOCUMENTS}")


def downgrade() -> None:
    # A view can't drop a column with CREATE OR REPLACE; its grant goes with it and is given again.
    op.execute("DROP VIEW admin_spending_documents")
    op.execute(f"CREATE VIEW admin_spending_documents AS {_DOCUMENTS_0026}")
    op.execute(f"GRANT SELECT ON admin_spending_documents TO {APP_ADMIN_ROLE}")
    op.drop_column("documents", "not_duplicate_of")

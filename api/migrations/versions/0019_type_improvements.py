"""Improvements from corrections (S-11.5, architecture §5.4 step 7).

- `type_corrected_documents(type, since)`: a SECURITY DEFINER function owned by app_owner (which
  bypasses row-level security) and executable only by app_user. The improver runs as the system,
  which row-level security shows no user's invoices. For one type it returns, for every invoice
  read with any of its versions that a user corrected after `since` (all of them when `since` is
  NULL): its document id, its owner and when it was last corrected, newest first. Ids and times
  only: no values, no field paths.
- `invoice_types.corrections_seen_at`: corrections up to this time have been used for an
  improvement attempt; only later ones count towards the next.
- `invoice_types.improving_at`: set while an improvement runs (a claim), so one runs at a time.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.config import APP_USER_ROLE

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CORRECTED = "type_corrected_documents(uuid, timestamptz)"


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION type_corrected_documents(type uuid, since timestamptz)
        RETURNS TABLE (document_id uuid, user_id uuid, corrected_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT i.document_id, i.user_id, max(c.at) AS corrected_at
            FROM invoices i
            JOIN invoice_type_versions v ON v.id = i.type_version_id
            JOIN corrections c ON c.invoice_id = i.id AND c.user_id = i.user_id
            WHERE v.type_id = type
            GROUP BY i.document_id, i.user_id
            HAVING since IS NULL OR max(c.at) > since
            ORDER BY corrected_at DESC, i.document_id
        $$
        """
    )
    op.execute(f"REVOKE ALL ON FUNCTION {_CORRECTED} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_CORRECTED} TO {APP_USER_ROLE}")
    op.add_column(
        "invoice_types",
        sa.Column("corrections_seen_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "invoice_types",
        sa.Column("improving_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("invoice_types", "improving_at")
    op.drop_column("invoice_types", "corrections_seen_at")
    op.execute(f"DROP FUNCTION IF EXISTS {_CORRECTED}")

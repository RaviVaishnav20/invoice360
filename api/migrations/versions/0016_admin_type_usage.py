"""Usage of each registry type, for the admin's Invoice types tab (S-10.3, §12, §13).

`admin_type_usage()` is a SECURITY DEFINER function owned by app_owner (which bypasses row-level
security) and executable only by app_user; the API calls it only for admins. It returns counts and
one timestamp per type, never an invoice, a user or any document content:

- `documents_processed`: invoices extracted with any version of the type
- `recent_count`: of those, created in the last 30 days
- `recent_needs_review`: of the recent ones, those the validators failed (sent to review; still
  counted after the user approved or fixed them)
- `last_used_at`: when the newest of them was created

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-18
"""

from collections.abc import Sequence

from alembic import op

from app.config import APP_USER_ROLE

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_USAGE = "admin_type_usage()"


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION admin_type_usage()
        RETURNS TABLE (
            type_id uuid,
            documents_processed bigint,
            recent_count bigint,
            recent_needs_review bigint,
            last_used_at timestamptz
        )
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT v.type_id,
                   count(*),
                   count(*) FILTER (WHERE i.created_at >= now() - interval '30 days'),
                   count(*) FILTER (
                       WHERE i.created_at >= now() - interval '30 days'
                         AND i.validation ->> 'passed' = 'false'
                   ),
                   max(i.created_at)
            FROM invoices i
            JOIN invoice_type_versions v ON v.id = i.type_version_id
            GROUP BY v.type_id
        $$
        """
    )
    op.execute(f"REVOKE ALL ON FUNCTION {_USAGE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_USAGE} TO {APP_USER_ROLE}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION IF EXISTS {_USAGE}")

"""Type watchdog and system audit entries (S-11.4, architecture §5.4 step 6, §13).

- `type_version_health(version, window)`: a SECURITY DEFINER function owned by app_owner (which
  bypasses row-level security) and executable only by app_user. The watchdog runs as the system,
  which row-level security shows no user's invoices. For one type version it returns three counts
  and nothing else: how many invoices were read with it, how many of the latest `window` were
  looked at, and how many of those need review or failed a validator. No ids, no users, no values.
- `invoice_type_versions.rollback_reason`: who rolled a version back and why (`{"by": "admin"}` or
  `{"by": "watchdog", "bad": 6, "window": 20}`). Not one of the frozen columns, like
  `rolled_back_at`.
- `audit_log.actor_id` becomes nullable: a NULL actor is the system (the watchdog, the background
  test).

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.config import APP_USER_ROLE

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_HEALTH = "type_version_health(uuid, integer)"


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION type_version_health(version uuid, window_size integer)
        RETURNS TABLE (total bigint, recent bigint, bad bigint)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            WITH latest AS (
                SELECT d.status = 'needs_review'
                       OR coalesce(i.validation -> 'fields', '{}'::jsonb) <> '{}'::jsonb AS is_bad
                FROM invoices i
                JOIN documents d ON d.id = i.document_id
                WHERE i.type_version_id = version
                ORDER BY i.updated_at DESC, i.id
                LIMIT greatest(window_size, 0)
            )
            SELECT (SELECT count(*) FROM invoices WHERE type_version_id = version),
                   (SELECT count(*) FROM latest),
                   (SELECT count(*) FROM latest WHERE is_bad)
        $$
        """
    )
    op.execute(f"REVOKE ALL ON FUNCTION {_HEALTH} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_HEALTH} TO {APP_USER_ROLE}")
    op.add_column(
        "invoice_type_versions",
        sa.Column("rollback_reason", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.alter_column("audit_log", "actor_id", existing_type=sa.Uuid(), nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM audit_log WHERE actor_id IS NULL")
    op.alter_column("audit_log", "actor_id", existing_type=sa.Uuid(), nullable=False)
    op.drop_column("invoice_type_versions", "rollback_reason")
    op.execute(f"DROP FUNCTION IF EXISTS {_HEALTH}")

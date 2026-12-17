"""Admin view and retry of failed documents, without document details (S-5.1, §13).

Two SECURITY DEFINER functions, owned by app_owner (which bypasses row-level security) and
executable only by app_user. The API calls them only for admins.

- `admin_failed_documents()` lists failed documents with only: id, owner, owner's name, the stage
  that failed, the error class and when. Never the filename, type, content or anything else.
- `admin_requeue_failed_document(id)` moves one failed document back to `queued` with an event
  and returns its owner, or NULL when it isn't failed. That's the only change it can make.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-17
"""

from collections.abc import Sequence

from alembic import op

from app.config import APP_USER_ROLE

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_LIST = "admin_failed_documents()"
_REQUEUE = "admin_requeue_failed_document(uuid)"


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION admin_failed_documents()
        RETURNS TABLE (
            document_id uuid,
            user_id uuid,
            user_display_name text,
            stage text,
            error text,
            failed_at timestamptz
        )
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT d.id, d.user_id, u.display_name::text,
                   e.details ->> 'stage', e.details ->> 'error', coalesce(e.at, d.updated_at)
            FROM documents d
            JOIN users u ON u.id = d.user_id
            LEFT JOIN LATERAL (
                SELECT ev.details, ev.at FROM document_events ev
                WHERE ev.document_id = d.id AND ev.to_status = 'failed'
                ORDER BY ev.at DESC, ev.id
                LIMIT 1
            ) e ON true
            WHERE d.status = 'failed'
            ORDER BY 6 DESC, 1
            LIMIT 200
        $$
        """
    )
    op.execute(
        """
        CREATE FUNCTION admin_requeue_failed_document(doc uuid)
        RETURNS uuid
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
        DECLARE
            owner_id uuid;
        BEGIN
            UPDATE documents SET status = 'queued', updated_at = now()
            WHERE id = doc AND status = 'failed'
            RETURNING user_id INTO owner_id;
            IF owner_id IS NULL THEN
                RETURN NULL;
            END IF;
            INSERT INTO document_events (user_id, document_id, from_status, to_status, details)
            VALUES (owner_id, doc, 'failed', 'queued', '{"retried_by": "admin"}'::jsonb);
            RETURN owner_id;
        END
        $$
        """
    )
    for fn in (_LIST, _REQUEUE):
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {fn} TO {APP_USER_ROLE}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION IF EXISTS {_REQUEUE}")
    op.execute(f"DROP FUNCTION IF EXISTS {_LIST}")

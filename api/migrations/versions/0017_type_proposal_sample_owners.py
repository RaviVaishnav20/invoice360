"""Owners of a type proposal's sample documents, for the type generator (S-11.2, §5.4, §13).

A proposal's samples come from any user, and the generator runs as the system, which row-level
security shows no user's documents. `type_proposal_sample_owners(proposal)` is a SECURITY DEFINER
function owned by app_owner (which bypasses row-level security) and executable only by app_user. It
returns, for one proposal, each sample document's id and its owner's id, and nothing else: no
content, no status, no filename. Only documents listed in that proposal are returned, and a deleted
sample simply drops out. The generator then reads each sample in its owner's own session.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-18
"""

from collections.abc import Sequence

from alembic import op

from app.config import APP_USER_ROLE

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OWNERS = "type_proposal_sample_owners(uuid)"


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION type_proposal_sample_owners(proposal uuid)
        RETURNS TABLE (document_id uuid, user_id uuid)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT d.id, d.user_id
            FROM type_proposals p
            CROSS JOIN LATERAL unnest(p.sample_documents) WITH ORDINALITY AS s(id, n)
            JOIN documents d ON d.id = s.id
            WHERE p.id = proposal
            ORDER BY s.n
        $$
        """
    )
    op.execute(f"REVOKE ALL ON FUNCTION {_OWNERS} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_OWNERS} TO {APP_USER_ROLE}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION IF EXISTS {_OWNERS}")

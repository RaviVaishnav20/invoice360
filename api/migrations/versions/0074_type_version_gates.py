"""Evaluation regression gate (S-33.1, architecture §5.2, §17).

- `type_version_gates`: one row per time the admin asks to switch a version on. The candidate is
  read on the type's eval set next to the version that was active (the baseline), and both
  versions' scores are kept here: metric ratios, counts and field names, never values. Global
  (no `user_id`): every session reads it, only an unscoped (system) session writes it. At most one
  gate per type is `testing` at a time (a partial unique index).
- `type_eval_documents(type, max)`: a SECURITY DEFINER function owned by app_owner (which bypasses
  row-level security) and executable only by app_user. The gate runs as the system, which
  row-level security shows no user's invoices. For one type it returns up to `max` invoices read
  with any of its versions that a user reviewed or corrected, newest first: document id, owner
  and when. Ids and times only: no values.

Revision ID: 0074
Revises: 0073
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.config import APP_USER_ROLE
from app.rls import disable_user_rls, enable_system_write_only, grant_app_user, revoke_app_user

revision: str = "0074"
down_revision: str | None = "0073"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "type_version_gates"
STATUSES = ("testing", "passed", "untested", "refused", "failed", "cancelled", "overridden")
_EVAL_DOCUMENTS = "type_eval_documents(uuid, integer)"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("type_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("baseline_version_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="testing", nullable=False),
        sa.Column("tolerance", sa.Numeric(5, 4), nullable=False),
        sa.Column("scores", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error", sa.String(length=100), nullable=True),
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        sa.Column("override_reason", sa.Text(), nullable=True),
        sa.Column("overridden_by", sa.Uuid(), nullable=True),
        sa.Column("overridden_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN (" + ", ".join(f"'{s}'" for s in STATUSES) + ")",
            name=op.f("ck_type_version_gates_status"),
        ),
        sa.CheckConstraint(
            "tolerance >= 0 AND tolerance <= 1", name=op.f("ck_type_version_gates_tolerance")
        ),
        sa.ForeignKeyConstraint(
            ["type_id"],
            ["invoice_types.id"],
            name=op.f("fk_type_version_gates_type_id_invoice_types"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["invoice_type_versions.id"],
            name=op.f("fk_type_version_gates_version_id_invoice_type_versions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["baseline_version_id"],
            ["invoice_type_versions.id"],
            name=op.f("fk_type_version_gates_baseline_version_id_invoice_type_versions"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name=op.f("fk_type_version_gates_requested_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["overridden_by"],
            ["users.id"],
            name=op.f("fk_type_version_gates_overridden_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_type_version_gates")),
    )
    op.create_index("ix_type_version_gates_version_id", TABLE, ["version_id", "created_at"])
    op.create_index(
        "uq_type_version_gates_one_testing",
        TABLE,
        ["type_id"],
        unique=True,
        postgresql_where=sa.text("status = 'testing'"),
    )
    grant_app_user(TABLE)
    enable_system_write_only(TABLE)

    op.execute(
        """
        CREATE FUNCTION type_eval_documents(type uuid, max integer)
        RETURNS TABLE (document_id uuid, user_id uuid, checked_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT i.document_id, i.user_id, greatest(i.reviewed_at, max(c.at)) AS checked_at
            FROM invoices i
            JOIN invoice_type_versions v ON v.id = i.type_version_id
            LEFT JOIN corrections c ON c.invoice_id = i.id AND c.user_id = i.user_id
            WHERE v.type_id = type
            GROUP BY i.id, i.document_id, i.user_id, i.reviewed_at, i.review_status
            HAVING i.review_status = 'reviewed' OR count(c.id) > 0
            ORDER BY checked_at DESC NULLS LAST, i.document_id
            LIMIT max
        $$
        """
    )
    op.execute(f"REVOKE ALL ON FUNCTION {_EVAL_DOCUMENTS} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_EVAL_DOCUMENTS} TO {APP_USER_ROLE}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION IF EXISTS {_EVAL_DOCUMENTS}")
    disable_user_rls(TABLE)
    revoke_app_user(TABLE)
    op.drop_table(TABLE)

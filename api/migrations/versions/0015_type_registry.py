"""The type registry: invoice_types, invoice_type_aliases, invoice_type_versions, type_proposals,
and invoices.type_version_id (S-10.1, §5.2, §16).

The four tables are global and written only by the system: every session reads them, only an
unscoped session writes them (`enable_system_write_only`). A trigger keeps a saved version's
content unchanged; only its scores and activation state may be updated.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-18
"""

import datetime as dt
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.rls import (
    disable_user_rls,
    enable_system_write_only,
    grant_app_user,
    revoke_app_user,
)

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("invoice_types", "invoice_type_aliases", "invoice_type_versions", "type_proposals")
KEY_PATTERN = r"^[a-z0-9_-]+\.[a-z]{2}\.[a-z0-9_-]+$"

# Columns of a saved version that may never change.
_FROZEN = (
    "type_id",
    "version",
    "prompt",
    "schema_ext",
    "detection_hints",
    "few_shots",
    "column_mapping",
    "model_pref",
    "source",
    "source_sha256",
)


def _now() -> sa.Column[dt.datetime]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def _updated() -> sa.Column[dt.datetime]:
    return sa.Column(
        "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def _id() -> sa.Column[uuid.UUID]:
    return sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False)


def upgrade() -> None:
    op.create_table(
        "invoice_types",
        _id(),
        sa.Column("key", sa.String(length=200), nullable=False),
        sa.Column("family", sa.String(length=16), nullable=False),
        sa.Column("display_name", sa.String(length=200), nullable=False),
        sa.Column("merchant_or_bank", sa.String(length=100), nullable=False),
        sa.Column("country", sa.String(length=2), nullable=False),
        sa.Column("category_or_account_type", sa.String(length=64), nullable=True),
        sa.Column("doc_kind", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        _now(),
        _updated(),
        sa.CheckConstraint(f"key ~ '{KEY_PATTERN}'", name=op.f("ck_invoice_types_key")),
        sa.CheckConstraint(
            "family IN ('invoice', 'statement')", name=op.f("ck_invoice_types_family")
        ),
        sa.CheckConstraint(
            "status IN ('active', 'disabled')", name=op.f("ck_invoice_types_status")
        ),
        sa.CheckConstraint(
            "origin IN ('seed', 'generated', 'manual')", name=op.f("ck_invoice_types_origin")
        ),
        sa.CheckConstraint("country ~ '^[A-Z]{2}$'", name=op.f("ck_invoice_types_country")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invoice_types")),
        sa.UniqueConstraint("key", name="uq_invoice_types_key"),
    )

    op.create_table(
        "invoice_type_aliases",
        _id(),
        sa.Column("type_id", sa.Uuid(), nullable=False),
        sa.Column("alias", sa.String(length=255), nullable=False),
        sa.Column("normalised_alias", sa.String(length=255), nullable=False),
        _now(),
        sa.CheckConstraint(
            "normalised_alias <> ''", name=op.f("ck_invoice_type_aliases_normalised_alias")
        ),
        sa.ForeignKeyConstraint(
            ["type_id"],
            ["invoice_types.id"],
            name=op.f("fk_invoice_type_aliases_type_id_invoice_types"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invoice_type_aliases")),
        sa.UniqueConstraint(
            "type_id", "normalised_alias", name="uq_invoice_type_aliases_type_alias"
        ),
    )
    op.create_index(
        "ix_invoice_type_aliases_normalised_alias", "invoice_type_aliases", ["normalised_alias"]
    )

    op.create_table(
        "invoice_type_versions",
        _id(),
        sa.Column("type_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("schema_ext", postgresql.JSONB(), nullable=True),
        sa.Column("detection_hints", postgresql.JSONB(), server_default="{}", nullable=False),
        sa.Column("few_shots", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("column_mapping", postgresql.JSONB(), nullable=True),
        sa.Column("model_pref", sa.String(length=64), nullable=True),
        sa.Column("source", sa.String(length=255), nullable=True),
        sa.Column("source_sha256", sa.String(length=64), nullable=True),
        sa.Column("eval_scores", postgresql.JSONB(), nullable=True),
        sa.Column("shadow_results", postgresql.JSONB(), nullable=True),
        sa.Column("activation", sa.String(length=16), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rolled_back_at", sa.DateTime(timezone=True), nullable=True),
        _now(),
        sa.CheckConstraint("version > 0", name=op.f("ck_invoice_type_versions_version")),
        sa.CheckConstraint(
            "activation IS NULL OR activation IN ('seed', 'auto', 'manual', 'rollback')",
            name=op.f("ck_invoice_type_versions_activation"),
        ),
        sa.CheckConstraint(
            "NOT is_active OR activated_at IS NOT NULL",
            name=op.f("ck_invoice_type_versions_active_has_time"),
        ),
        sa.ForeignKeyConstraint(
            ["type_id"],
            ["invoice_types.id"],
            name=op.f("fk_invoice_type_versions_type_id_invoice_types"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invoice_type_versions")),
        sa.UniqueConstraint("type_id", "version", name="uq_invoice_type_versions_type_version"),
    )
    op.create_index(
        "uq_invoice_type_versions_one_active",
        "invoice_type_versions",
        ["type_id"],
        unique=True,
        postgresql_where=sa.text("is_active"),
    )
    changed = " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in _FROZEN)
    op.execute(
        f"""
        CREATE FUNCTION invoice_type_versions_frozen() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF {changed} THEN
                RAISE EXCEPTION 'a saved type version never changes: add a new version'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER invoice_type_versions_frozen BEFORE UPDATE ON invoice_type_versions "
        "FOR EACH ROW EXECUTE FUNCTION invoice_type_versions_frozen()"
    )

    op.create_table(
        "type_proposals",
        _id(),
        sa.Column("key", sa.String(length=200), nullable=False),
        sa.Column("merchant", sa.String(length=255), nullable=True),
        sa.Column("country", sa.String(length=2), nullable=True),
        sa.Column("doc_kind", sa.String(length=64), nullable=True),
        sa.Column(
            "sample_documents", postgresql.ARRAY(sa.Uuid()), server_default="{}", nullable=False
        ),
        sa.Column("status", sa.String(length=16), server_default="collecting", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        _now(),
        _updated(),
        sa.CheckConstraint(f"key ~ '{KEY_PATTERN}'", name=op.f("ck_type_proposals_key")),
        sa.CheckConstraint(
            "status IN ('collecting', 'generating', 'testing', 'active', 'failed')",
            name=op.f("ck_type_proposals_status"),
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_type_proposals_attempts")),
        sa.CheckConstraint("country ~ '^[A-Z]{2}$'", name=op.f("ck_type_proposals_country")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_type_proposals")),
        sa.UniqueConstraint("key", name="uq_type_proposals_key"),
    )

    for table in TABLES:
        grant_app_user(table)
        enable_system_write_only(table)

    op.add_column("invoices", sa.Column("type_version_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_invoices_type_version_id_invoice_type_versions"),
        "invoices",
        "invoice_type_versions",
        ["type_version_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_invoices_type_version_id", "invoices", ["type_version_id"])


def downgrade() -> None:
    op.drop_index("ix_invoices_type_version_id", table_name="invoices")
    op.drop_constraint(
        op.f("fk_invoices_type_version_id_invoice_type_versions"), "invoices", type_="foreignkey"
    )
    op.drop_column("invoices", "type_version_id")
    for table in reversed(TABLES):
        disable_user_rls(table)
        revoke_app_user(table)
    op.drop_table("type_proposals")
    op.execute("DROP TRIGGER invoice_type_versions_frozen ON invoice_type_versions")
    op.execute("DROP FUNCTION invoice_type_versions_frozen()")
    op.drop_index("uq_invoice_type_versions_one_active", table_name="invoice_type_versions")
    op.drop_table("invoice_type_versions")
    op.drop_index("ix_invoice_type_aliases_normalised_alias", table_name="invoice_type_aliases")
    op.drop_table("invoice_type_aliases")
    op.drop_table("invoice_types")

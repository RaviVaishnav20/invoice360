"""merchants, invoices, line_items, corrections (S-7.3, §16).

`merchants` is global (granted to app_user, no row-level security). The other three are
user-owned with row-level security, and reference their parent by `(id, user_id)`.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-18
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# User-owned, in creation order (children last).
USER_TABLES = ("invoices", "line_items", "corrections")

MONEY = sa.Numeric(14, 2)
FINE = sa.Numeric(16, 4)


def _id() -> sa.Column[Any]:
    return sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False)


def _user_id(table: str) -> tuple[sa.Column[Any], sa.ForeignKeyConstraint]:
    return (
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f(f"fk_{table}_user_id_users"), ondelete="CASCADE"
        ),
    )


def _now(name: str) -> sa.Column[Any]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "merchants",
        _id(),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("normalised_name", sa.String(length=255), nullable=False),
        sa.Column("platform", sa.String(length=100), nullable=True),
        sa.Column("country", sa.String(length=2), nullable=True),
        sa.Column("tax_id", sa.String(length=64), nullable=True),
        sa.Column(
            "aliases", postgresql.ARRAY(sa.String(length=255)), server_default="{}", nullable=False
        ),
        _now("created_at"),
        sa.CheckConstraint("normalised_name <> ''", name=op.f("ck_merchants_normalised_name")),
        sa.CheckConstraint("country ~ '^[A-Z]{2}$'", name=op.f("ck_merchants_country")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_merchants")),
        sa.UniqueConstraint(
            "normalised_name",
            "country",
            name="uq_merchants_normalised_name_country",
            postgresql_nulls_not_distinct=True,
        ),
    )

    op.create_table(
        "invoices",
        _id(),
        *_user_id("invoices"),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("merchant_id", sa.Uuid(), nullable=True),
        sa.Column("doc_kind", sa.String(length=32), nullable=True),
        sa.Column("invoice_no", sa.Text(), nullable=True),
        sa.Column("order_no", sa.Text(), nullable=True),
        sa.Column("date", sa.Date(), nullable=True),
        sa.Column("country", sa.String(length=2), nullable=True),
        sa.Column("currency", sa.String(length=3), nullable=True),
        sa.Column("subtotal", MONEY, nullable=True),
        sa.Column("tax_total", MONEY, nullable=True),
        sa.Column("discount", MONEY, nullable=True),
        sa.Column("shipping", MONEY, nullable=True),
        sa.Column("grand_total", MONEY, nullable=True),
        sa.Column("payment_method", sa.String(length=32), nullable=True),
        sa.Column("card_last4", sa.String(length=4), nullable=True),
        sa.Column(
            "extras",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("raw_extraction", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("provisional", sa.Boolean(), server_default="true", nullable=False),
        _now("created_at"),
        _now("updated_at"),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_invoices_currency")),
        sa.CheckConstraint("country ~ '^[A-Z]{2}$'", name=op.f("ck_invoices_country")),
        sa.CheckConstraint("card_last4 ~ '^[0-9]{4}$'", name=op.f("ck_invoices_card_last4")),
        sa.ForeignKeyConstraint(
            ["document_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_invoices_document_id_documents",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["merchant_id"],
            ["merchants.id"],
            name=op.f("fk_invoices_merchant_id_merchants"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invoices")),
        sa.UniqueConstraint("id", "user_id", name="uq_invoices_id_user_id"),
        sa.UniqueConstraint("document_id", name="uq_invoices_document_id"),
    )
    op.create_index("ix_invoices_user_id_date", "invoices", ["user_id", "date"], unique=False)
    op.create_index("ix_invoices_merchant_id", "invoices", ["merchant_id"], unique=False)

    op.create_table(
        "line_items",
        _id(),
        *_user_id("line_items"),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("line_no", sa.Integer(), nullable=False),
        sa.Column("description_raw", sa.Text(), nullable=False),
        sa.Column("qty", FINE, nullable=True),
        sa.Column("unit", sa.Text(), nullable=True),
        sa.Column("unit_price", FINE, nullable=True),
        sa.Column("line_total", MONEY, nullable=True),
        sa.Column("tax_rate", sa.Numeric(5, 2), nullable=True),
        sa.Column("tax_amount", MONEY, nullable=True),
        sa.Column("hsn_code", sa.String(length=8), nullable=True),
        sa.Column(
            "extras",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        _now("created_at"),
        sa.CheckConstraint("line_no >= 1", name=op.f("ck_line_items_line_no")),
        sa.CheckConstraint(
            "tax_rate >= 0 AND tax_rate <= 100", name=op.f("ck_line_items_tax_rate")
        ),
        sa.CheckConstraint("hsn_code ~ '^[0-9]{4,8}$'", name=op.f("ck_line_items_hsn_code")),
        sa.ForeignKeyConstraint(
            ["invoice_id", "user_id"],
            ["invoices.id", "invoices.user_id"],
            name="fk_line_items_invoice_id_invoices",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_line_items")),
        sa.UniqueConstraint("invoice_id", "line_no", name="uq_line_items_invoice_id_line_no"),
    )

    op.create_table(
        "corrections",
        _id(),
        *_user_id("corrections"),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("field_path", sa.String(length=255), nullable=False),
        sa.Column("old_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("new_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        _now("at"),
        sa.CheckConstraint("field_path <> ''", name=op.f("ck_corrections_field_path")),
        sa.ForeignKeyConstraint(
            ["invoice_id", "user_id"],
            ["invoices.id", "invoices.user_id"],
            name="fk_corrections_invoice_id_invoices",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_corrections")),
    )
    op.create_index(
        "ix_corrections_invoice_id_at", "corrections", ["invoice_id", "at"], unique=False
    )

    grant_app_user("merchants")
    for table in USER_TABLES:
        grant_app_user(table)
        enable_user_rls(table)


def downgrade() -> None:
    for table in reversed(USER_TABLES):
        disable_user_rls(table)
        revoke_app_user(table)
    revoke_app_user("merchants")
    op.drop_index("ix_corrections_invoice_id_at", table_name="corrections")
    op.drop_table("corrections")
    op.drop_table("line_items")
    op.drop_index("ix_invoices_merchant_id", table_name="invoices")
    op.drop_index("ix_invoices_user_id_date", table_name="invoices")
    op.drop_table("invoices")
    op.drop_table("merchants")

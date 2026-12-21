"""Warranties (S-20.1, architecture §11, §16).

- `warranties` (per user, row-level security): one row per line item and kind (`standard` or
  `extended`), with its period in months, start and end dates, where the period came from
  (`invoice`, `default` or `user`), the provider, the serial number or IMEI and the last day to
  return the item. `app.warranties` writes it after an invoice is read or edited.
- `line_items.parent_line_id`: an extended warranty line points at the item it covers.
- `line_items (id, user_id)` is unique, so a warranty references its line item together with its
  user and can never point at another user's item.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "warranties"


def upgrade() -> None:
    op.add_column("line_items", sa.Column("parent_line_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_line_items_parent_line_id_line_items"),
        "line_items",
        "line_items",
        ["parent_line_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint("uq_line_items_id_user_id", "line_items", ["id", "user_id"])

    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("line_item_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("period_months", sa.Integer(), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=True),
        sa.Column("serial_no", sa.Text(), nullable=True),
        sa.Column("return_by", sa.Date(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("kind IN ('standard', 'extended')", name=op.f("ck_warranties_kind")),
        sa.CheckConstraint(
            "source IN ('invoice', 'default', 'user')", name=op.f("ck_warranties_source")
        ),
        sa.CheckConstraint("period_months > 0", name=op.f("ck_warranties_period_months")),
        sa.CheckConstraint("ends_on > starts_on", name=op.f("ck_warranties_dates")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_warranties_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["line_item_id", "user_id"],
            ["line_items.id", "line_items.user_id"],
            name="fk_warranties_line_item_id_line_items",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id", "user_id"],
            ["invoices.id", "invoices.user_id"],
            name="fk_warranties_invoice_id_invoices",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_warranties")),
        sa.UniqueConstraint("line_item_id", "kind", name="uq_warranties_line_item_id_kind"),
    )
    op.create_index("ix_warranties_invoice_id", TABLE, ["invoice_id"])
    op.create_index("ix_warranties_user_id_ends_on", TABLE, ["user_id", "ends_on"])
    grant_app_user(TABLE)
    enable_user_rls(TABLE)


def downgrade() -> None:
    disable_user_rls(TABLE)
    revoke_app_user(TABLE)
    op.drop_table(TABLE)
    op.drop_constraint("uq_line_items_id_user_id", "line_items", type_="unique")
    op.drop_constraint(
        op.f("fk_line_items_parent_line_id_line_items"), "line_items", type_="foreignkey"
    )
    op.drop_column("line_items", "parent_line_id")

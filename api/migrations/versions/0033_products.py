"""Products and their names (S-19.1, architecture §11, §16).

- `products` (global): one row per product, by `key` (its normalised brand and variant, without
  pack size), with a display name, a base unit (`L`, `kg`, `pcs`) and a category.
- `product_aliases` (global): a normalised raw line description → its product, with how the match
  was made (`exact`, `fuzzy`, `ai`, `new`), so each raw name is matched once.
- `line_items.product_id`, `pack_size` and `pack_unit`: the item's product and the size of one
  unit bought, in a base unit, so unit prices can be worked out (price per litre or per kg).

Both global tables are read by every session and written only by an unscoped (system) one.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-21
"""

import datetime as dt
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_system_write_only, grant_app_user, revoke_app_user

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PRODUCTS = "products"
ALIASES = "product_aliases"
UNITS = "'L', 'kg', 'pcs'"
METHODS = "'exact', 'fuzzy', 'ai', 'new'"


def _timestamps() -> list[sa.Column[dt.datetime]]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.create_table(
        PRODUCTS,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("unit", sa.String(8), nullable=True),
        sa.Column("category_id", sa.Uuid(), nullable=True),
        *_timestamps(),
        sa.CheckConstraint("key <> ''", name=op.f("ck_products_key")),
        sa.CheckConstraint(f"unit IS NULL OR unit IN ({UNITS})", name=op.f("ck_products_unit")),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name=op.f("fk_products_category_id_categories"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_products")),
        sa.UniqueConstraint("key", name=op.f("uq_products_key")),
    )
    op.create_index(op.f("ix_products_category_id"), PRODUCTS, ["category_id"])
    grant_app_user(PRODUCTS)
    enable_system_write_only(PRODUCTS)

    op.create_table(
        ALIASES,
        sa.Column("alias", sa.String(255), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("method", sa.String(8), nullable=False),
        sa.Column("prompt_version", sa.String(64), nullable=True),
        *_timestamps(),
        sa.CheckConstraint("alias <> ''", name=op.f("ck_product_aliases_alias")),
        sa.CheckConstraint(f"method IN ({METHODS})", name=op.f("ck_product_aliases_method")),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name=op.f("fk_product_aliases_product_id_products"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("alias", name=op.f("pk_product_aliases")),
    )
    op.create_index(op.f("ix_product_aliases_product_id"), ALIASES, ["product_id"])
    grant_app_user(ALIASES)
    enable_system_write_only(ALIASES)

    op.add_column("line_items", sa.Column("product_id", sa.Uuid(), nullable=True))
    op.add_column("line_items", sa.Column("pack_size", sa.Numeric(12, 3), nullable=True))
    op.add_column("line_items", sa.Column("pack_unit", sa.String(8), nullable=True))
    op.create_foreign_key(
        op.f("fk_line_items_product_id_products"),
        "line_items",
        PRODUCTS,
        ["product_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_line_items_product_id"), "line_items", ["product_id"])
    op.create_check_constraint(
        op.f("ck_line_items_pack_unit"),
        "line_items",
        f"pack_unit IS NULL OR pack_unit IN ({UNITS})",
    )
    op.create_check_constraint(
        op.f("ck_line_items_pack_size"), "line_items", "pack_size IS NULL OR pack_size > 0"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_line_items_pack_size"), "line_items", type_="check")
    op.drop_constraint(op.f("ck_line_items_pack_unit"), "line_items", type_="check")
    op.drop_index(op.f("ix_line_items_product_id"), table_name="line_items")
    op.drop_constraint(op.f("fk_line_items_product_id_products"), "line_items", type_="foreignkey")
    op.drop_column("line_items", "pack_unit")
    op.drop_column("line_items", "pack_size")
    op.drop_column("line_items", "product_id")
    disable_user_rls(ALIASES)
    revoke_app_user(ALIASES)
    op.drop_table(ALIASES)
    disable_user_rls(PRODUCTS)
    revoke_app_user(PRODUCTS)
    op.drop_table(PRODUCTS)

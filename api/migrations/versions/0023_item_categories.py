"""Line-item categories (S-13.2, architecture §11, §16).

- `line_items.category_id` and `category_source`: the item's category and how it was chosen
  (`override`, `rule`, `cache`, `ai`, `user`). Deleting a category leaves its items uncategorised.
- `item_category_cache` (global): normalised description → category, filled from AI answers. Every
  session reads it; only an unscoped (system) session writes it.
- `user_category_overrides`: a user's own normalised description → category, from recategorising
  an item. Row-level security: each user sees only their own.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-19
"""

import datetime as dt
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import (
    disable_user_rls,
    enable_system_write_only,
    enable_user_rls,
    grant_app_user,
    revoke_app_user,
)

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CACHE = "item_category_cache"
OVERRIDES = "user_category_overrides"
SOURCES = ("override", "rule", "cache", "ai", "user")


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
    sources = ", ".join(f"'{s}'" for s in SOURCES)
    op.add_column("line_items", sa.Column("category_id", sa.Uuid(), nullable=True))
    op.add_column("line_items", sa.Column("category_source", sa.String(16), nullable=True))
    op.create_foreign_key(
        op.f("fk_line_items_category_id_categories"),
        "line_items",
        "categories",
        ["category_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_line_items_category_id"), "line_items", ["category_id"])
    op.create_check_constraint(
        op.f("ck_line_items_category_source"),
        "line_items",
        f"category_source IS NULL OR category_source IN ({sources})",
    )

    op.create_table(
        CACHE,
        sa.Column("description", sa.String(255), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("prompt_version", sa.String(64), nullable=True),
        *_timestamps(),
        sa.CheckConstraint("description <> ''", name=op.f("ck_item_category_cache_description")),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name=op.f("fk_item_category_cache_category_id_categories"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("description", name=op.f("pk_item_category_cache")),
    )
    op.create_index(op.f("ix_item_category_cache_category_id"), CACHE, ["category_id"])
    grant_app_user(CACHE)
    enable_system_write_only(CACHE)

    op.create_table(
        OVERRIDES,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("description", sa.String(255), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        *_timestamps(),
        sa.CheckConstraint(
            "description <> ''", name=op.f("ck_user_category_overrides_description")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_category_overrides_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name=op.f("fk_user_category_overrides_category_id_categories"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_category_overrides")),
        sa.UniqueConstraint(
            "user_id", "description", name=op.f("uq_user_category_overrides_user_id")
        ),
    )
    op.create_index(op.f("ix_user_category_overrides_category_id"), OVERRIDES, ["category_id"])
    grant_app_user(OVERRIDES)
    enable_user_rls(OVERRIDES)


def downgrade() -> None:
    disable_user_rls(OVERRIDES)
    revoke_app_user(OVERRIDES)
    op.drop_table(OVERRIDES)
    disable_user_rls(CACHE)
    revoke_app_user(CACHE)
    op.drop_table(CACHE)
    op.drop_constraint(op.f("ck_line_items_category_source"), "line_items", type_="check")
    op.drop_index(op.f("ix_line_items_category_id"), table_name="line_items")
    op.drop_constraint(
        op.f("fk_line_items_category_id_categories"), "line_items", type_="foreignkey"
    )
    op.drop_column("line_items", "category_source")
    op.drop_column("line_items", "category_id")

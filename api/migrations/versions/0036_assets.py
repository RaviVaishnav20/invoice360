"""Assets (S-20.2, architecture §11, §16).

- `assets` (per user, row-level security): an item the user marked as sold or disposed, and when.
- `asset_photos` (per user, row-level security): photos of warranty cards or serial labels.

Both reference their line item together with its user, and go with it.

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-21
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("assets", "asset_photos")


def _common(table: str) -> list[Any]:
    return [
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("line_item_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f(f"fk_{table}_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["line_item_id", "user_id"],
            ["line_items.id", "line_items.user_id"],
            name=f"fk_{table}_line_item_id_line_items",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{table}")),
    ]


def upgrade() -> None:
    op.create_table(
        "assets",
        *_common("assets"),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("status_on", sa.Date(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("status IN ('sold', 'disposed')", name=op.f("ck_assets_status")),
        sa.UniqueConstraint("line_item_id", name="uq_assets_line_item_id"),
    )
    op.create_table(
        "asset_photos",
        *_common("asset_photos"),
        sa.Column("file_key", sa.Text(), nullable=False),
        sa.Column("original_filename", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("size_bytes > 0", name=op.f("ck_asset_photos_size_bytes")),
    )
    op.create_index("ix_asset_photos_line_item_id", "asset_photos", ["line_item_id"])
    for table in TABLES:
        grant_app_user(table)
        enable_user_rls(table)


def downgrade() -> None:
    for table in reversed(TABLES):
        disable_user_rls(table)
        revoke_app_user(table)
        op.drop_table(table)

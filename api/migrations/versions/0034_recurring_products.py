"""Products each user buys regularly (S-19.2, architecture §11, §16).

- `recurring_products` (per user, row-level security): a product bought on 3 or more days with
  fairly regular gaps, with how many days, the average gap in days, the gaps' coefficient of
  variation, and the first and last day it was bought. The nightly job
  (`app.products.recurring`) rewrites each user's rows.

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "recurring_products"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("purchases", sa.Integer(), nullable=False),
        sa.Column("avg_gap_days", sa.Numeric(7, 2), nullable=False),
        sa.Column("gap_cv", sa.Numeric(6, 3), nullable=False),
        sa.Column("first_bought_on", sa.Date(), nullable=False),
        sa.Column("last_bought_on", sa.Date(), nullable=False),
        sa.Column(
            "detected_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("purchases >= 3", name=op.f("ck_recurring_products_purchases")),
        sa.CheckConstraint("avg_gap_days > 0", name=op.f("ck_recurring_products_avg_gap_days")),
        sa.CheckConstraint("gap_cv >= 0", name=op.f("ck_recurring_products_gap_cv")),
        sa.CheckConstraint(
            "first_bought_on < last_bought_on", name=op.f("ck_recurring_products_dates")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_recurring_products_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            name=op.f("fk_recurring_products_product_id_products"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recurring_products")),
        sa.UniqueConstraint(
            "user_id", "product_id", name="uq_recurring_products_user_id_product_id"
        ),
    )
    op.create_index(op.f("ix_recurring_products_product_id"), TABLE, ["product_id"])
    grant_app_user(TABLE)
    enable_user_rls(TABLE)


def downgrade() -> None:
    disable_user_rls(TABLE)
    revoke_app_user(TABLE)
    op.drop_table(TABLE)

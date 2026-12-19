"""Spending categories (S-13.1, architecture §11).

`categories`: one tree shared by every user (global, no `user_id`). Every session reads it; only an
unscoped (system) session writes it, so only the admin endpoints change it. Seeded here with the
starting tree; the admin edits it from then on.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

from app.rls import disable_user_rls, enable_system_write_only, grant_app_user, revoke_app_user

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "categories"
NATURES = ("durable", "consumable", "dining", "service", "travel", "fee")

# (name, default purchase nature, sub-categories as (name, nature)). Frozen with this migration:
# later changes to the tree are the admin's, or a new migration's.
SEED: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = (
    (
        "Groceries",
        "consumable",
        (
            ("Dairy", "consumable"),
            ("Produce", "consumable"),
            ("Bakery", "consumable"),
            ("Household", "consumable"),
        ),
    ),
    ("Dining", "dining", ()),
    (
        "Electronics",
        "durable",
        (
            ("TV", "durable"),
            ("Laptop", "durable"),
            ("Phone", "durable"),
            ("Accessories", "durable"),
        ),
    ),
    ("Appliances", "durable", ()),
    ("Fashion", "durable", ()),
    ("Health and pharmacy", "consumable", ()),
    ("Home", "durable", ()),
    ("Fuel and transport", "consumable", ()),
    ("Travel", "travel", ()),
    ("Utilities and telecom", "service", ()),
    ("Subscriptions", "service", ()),
    ("Education", "service", ()),
    ("Bank and transfer fees", "fee", ()),
    ("Cash", "service", ()),
    ("Transfers to others", "service", ()),
    ("Other", "service", ()),
)

_INSERT = sa.text(
    "INSERT INTO categories (parent_id, name, default_purchase_nature, position) "
    "VALUES (:parent_id, :name, :nature, :position) RETURNING id"
)


def seed(bind: Connection) -> None:
    """Insert the starting tree. Tests call this too (the test database is emptied per test)."""
    for position, (name, nature, children) in enumerate(SEED):
        parent_id = bind.execute(
            _INSERT, {"parent_id": None, "name": name, "nature": nature, "position": position}
        ).scalar_one()
        for child_position, (child, child_nature) in enumerate(children):
            bind.execute(
                _INSERT,
                {
                    "parent_id": parent_id,
                    "name": child,
                    "nature": child_nature,
                    "position": child_position,
                },
            )


def upgrade() -> None:
    natures = ", ".join(f"'{n}'" for n in NATURES)
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("default_purchase_nature", sa.String(length=16), nullable=False),
        sa.Column("position", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            f"default_purchase_nature IN ({natures})", name=op.f("ck_categories_purchase_nature")
        ),
        sa.CheckConstraint("length(btrim(name)) > 0", name=op.f("ck_categories_name_not_blank")),
        sa.CheckConstraint(
            "parent_id IS NULL OR parent_id <> id", name=op.f("ck_categories_not_own_parent")
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["categories.id"],
            name=op.f("fk_categories_parent_id_categories"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_categories")),
    )
    op.create_index(op.f("ix_categories_parent_id"), TABLE, ["parent_id"])
    op.create_index(
        "uq_categories_parent_name",
        TABLE,
        ["parent_id", sa.text("lower(name)")],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    grant_app_user(TABLE)
    enable_system_write_only(TABLE)
    seed(op.get_bind())


def downgrade() -> None:
    disable_user_rls(TABLE)
    revoke_app_user(TABLE)
    op.drop_index("uq_categories_parent_name", table_name=TABLE)
    op.drop_index(op.f("ix_categories_parent_id"), table_name=TABLE)
    op.drop_table(TABLE)

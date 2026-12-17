"""Table access for app_user, and the notifications table with row-level security (S-2.4).

Runs as app_owner. The roles themselves are created by `python -m app.db_roles` (cluster-wide, so
not in a migration), which runs before migrations.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Global tables the API reads and writes for every user (no user_id, no row-level security).
GLOBAL_TABLES = ("users", "audit_log")


def upgrade() -> None:
    for table in GLOBAL_TABLES:
        grant_app_user(table)

    op.create_table(
        "notifications",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("type", sa.String(length=64), server_default="info", nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("link", sa.String(length=500), nullable=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_notifications_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notifications")),
    )
    op.create_index(
        "ix_notifications_user_id_created_at", "notifications", ["user_id", "created_at"]
    )
    grant_app_user("notifications")
    enable_user_rls("notifications")


def downgrade() -> None:
    disable_user_rls("notifications")
    revoke_app_user("notifications")
    op.drop_index("ix_notifications_user_id_created_at", table_name="notifications")
    op.drop_table("notifications")
    for table in GLOBAL_TABLES:
        revoke_app_user(table)

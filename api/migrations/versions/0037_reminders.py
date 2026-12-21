"""Warranty and return reminders (S-20.3, architecture §11, §16).

- `reminders_sent` (per user, row-level security): each reminder the daily job sent, so it is sent
  exactly once.
- `users.notify_warranty_expiry`, `users.notify_return_window`: the user's reminder preferences,
  on by default.

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PREFERENCES = ("notify_warranty_expiry", "notify_return_window")


def upgrade() -> None:
    for column in PREFERENCES:
        op.add_column(
            "users", sa.Column(column, sa.Boolean(), server_default=sa.true(), nullable=False)
        )
    op.create_table(
        "reminders_sent",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("sent_on", sa.Date(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_reminders_sent_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reminders_sent")),
        sa.UniqueConstraint("user_id", "key", name="uq_reminders_sent_user_id_key"),
    )
    grant_app_user("reminders_sent")
    enable_user_rls("reminders_sent")


def downgrade() -> None:
    disable_user_rls("reminders_sent")
    revoke_app_user("reminders_sent")
    op.drop_table("reminders_sent")
    for column in reversed(PREFERENCES):
        op.drop_column("users", column)

"""The card payment due reminder preference (S-29.2).

- `users.notify_card_due`: the user's switch for the reminder 3 days before a credit card's
  payment is due (`app.accounts.reminders`); on by default.

Revision ID: 0063
Revises: 0062
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0063"
down_revision: str | None = "0062"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("notify_card_due", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_column("users", "notify_card_due")

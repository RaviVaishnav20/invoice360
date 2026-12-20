"""users.is_demo and merchants.is_demo: rows made by the demo data generator (S-14.1, §17).

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for table in ("users", "merchants"):
        op.add_column(
            table,
            sa.Column("is_demo", sa.Boolean(), server_default=sa.false(), nullable=False),
        )


def downgrade() -> None:
    for table in ("users", "merchants"):
        op.drop_column(table, "is_demo")

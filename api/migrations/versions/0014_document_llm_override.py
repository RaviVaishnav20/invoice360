"""documents.llm_override: the provider an admin picked for a stage's next run (S-8.3, §14).

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("llm_override", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("documents", "llm_override")

"""documents.extraction: the raw JSON read from an invoice (S-7.2, §4.1 stage 6).

The extract stage stores the model's answer, validated against the composed schema, with the
prompt version and schema layers used. S-7.3 turns it into invoice rows.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("extraction", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("documents", "extraction")

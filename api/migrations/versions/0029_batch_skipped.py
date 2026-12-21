"""batches.skipped: the files of a batch that were not stored, with why (S-17.1, §7).

A ZIP's unsupported entries and any other file the upload rejected are listed here as
`[{"filename": ..., "reason": ...}]`, so the Upload tab can show them with the batch after a
reload. The table already has row-level security.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "batches",
        sa.Column("skipped", JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("batches", "skipped")

"""Say what an uploaded file is (S-34.21, architecture §4.1).

- `documents.user_kind`: what the user said the file is, on the Upload screen or with "Read again
  as…": invoice, statement, investment, travel, contract or other. Null is "Detect automatically".
  Triage follows it; a statement or contract skips triage.

The table already has row-level security; no new grants. The admin views don't read the column.

Revision ID: 0086
Revises: 0085
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0086"
down_revision: str | None = "0085"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECK = "ck_documents_user_kind"


def upgrade() -> None:
    op.add_column("documents", sa.Column("user_kind", sa.String(16), nullable=True))
    op.create_check_constraint(
        op.f(_CHECK),
        "documents",
        "user_kind IN ('invoice', 'statement', 'investment', 'travel', 'contract', 'other')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f(_CHECK), "documents", type_="check")
    op.drop_column("documents", "user_kind")

"""Wrong password tries on a document (S-24.3, architecture §9.2).

- `documents.password_attempts`: how many passwords the user typed for a `password_needed`
  document that didn't open it. Five per document; back to 0 when it opens or its file is
  replaced.

Revision ID: 0048
Revises: 0047
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0048"
down_revision: str | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("password_attempts", sa.SmallInteger(), server_default="0", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_documents_password_attempts"), "documents", "password_attempts BETWEEN 0 AND 5"
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_documents_password_attempts"), "documents", type_="check")
    op.drop_column("documents", "password_attempts")

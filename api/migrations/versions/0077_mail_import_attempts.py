"""Retrying failed Gmail imports (REVIEW H3, architecture §8.4).

- `mail_messages.import_attempts`: how many times the email's import was tried since the user last
  asked for it. The 5-minute sync tries a failed import again until it reaches
  `MAX_IMPORT_ATTEMPTS`; trying again by hand starts the count again.

The table already has row-level security; no new grants.

Revision ID: 0077
Revises: 0076
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0077"
down_revision: str | None = "0076"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "mail_messages",
        sa.Column("import_attempts", sa.SmallInteger(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("mail_messages", "import_attempts")

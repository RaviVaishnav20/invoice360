"""Markers for Gmail review (S-31.3, architecture §8.3).

- `mail_messages.markers`: what the user already has of an email, set with its quick read:
  `already_imported`, `matches_invoice` or `pays_invoice`. Empty until then.

`mail_messages.group_key` (from S-31.1) is filled from the same quick read.

Revision ID: 0070
Revises: 0069
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0070"
down_revision: str | None = "0069"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "mail_messages",
        sa.Column(
            "markers",
            postgresql.ARRAY(sa.String(32)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("mail_messages", "markers")

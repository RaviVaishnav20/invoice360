"""Quick-read labels and default ticks for Gmail review (S-31.2, architecture §8.3).

- `mail_review_sessions.label_status`: whether the AI quick read of the latest page is `pending`,
  `done` or `failed`. NULL before the first page is saved.
- `mail_messages.ticked`: whether the email is ticked on the review screen. The quick read sets
  the default from the §8.3 table; false until then.

Revision ID: 0069
Revises: 0068
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0069"
down_revision: str | None = "0068"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("mail_review_sessions", sa.Column("label_status", sa.String(16), nullable=True))
    op.create_check_constraint(
        op.f("ck_mail_review_sessions_label_status"),
        "mail_review_sessions",
        "label_status IN ('pending', 'done', 'failed')",
    )
    op.add_column(
        "mail_messages",
        sa.Column("ticked", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("mail_messages", "ticked")
    op.drop_constraint(
        op.f("ck_mail_review_sessions_label_status"), "mail_review_sessions", type_="check"
    )
    op.drop_column("mail_review_sessions", "label_status")

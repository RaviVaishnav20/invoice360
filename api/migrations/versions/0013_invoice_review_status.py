"""invoices.review_status and reviewed_at: set when a user saves an invoice (S-8.2, §16).

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "invoices",
        sa.Column("review_status", sa.String(16), nullable=False, server_default="unreviewed"),
    )
    op.add_column("invoices", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        op.f("ck_invoices_review_status"),
        "invoices",
        "review_status IN ('unreviewed', 'reviewed')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_invoices_review_status"), "invoices", type_="check")
    op.drop_column("invoices", "reviewed_at")
    op.drop_column("invoices", "review_status")

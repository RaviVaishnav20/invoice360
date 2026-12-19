"""invoices.fx_rate and invoices.grand_total_aed: the total in AED as of the invoice date (S-12.2,
§6.2).

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("invoices", sa.Column("fx_rate", sa.Numeric(24, 12), nullable=True))
    op.add_column("invoices", sa.Column("grand_total_aed", sa.Numeric(14, 2), nullable=True))
    op.create_index(
        "ix_invoices_user_id_grand_total_aed", "invoices", ["user_id", "grand_total_aed"]
    )


def downgrade() -> None:
    op.drop_index("ix_invoices_user_id_grand_total_aed", table_name="invoices")
    op.drop_column("invoices", "grand_total_aed")
    op.drop_column("invoices", "fx_rate")

"""The account or card an invoice was paid with, set by the user (S-34.9, architecture §10.4).

`invoices.paid_account_id` names the user's account the invoice was paid with when no statement
row is linked to it yet. "Paid from" then counts it under that account instead of "Not linked to
an account", and payment matching looks for its row in that account's statements only.

Deleting the account clears only this column (`SET NULL (paid_account_id)`, PostgreSQL 15+), never
the row's `user_id`.

The table already has row-level security; no new grants. The admin views don't read the column.

Revision ID: 0079
Revises: 0078
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0079"
down_revision: str | None = "0078"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("invoices", sa.Column("paid_account_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_invoices_paid_account_id_accounts",
        "invoices",
        "accounts",
        ["paid_account_id", "user_id"],
        ["id", "user_id"],
        ondelete="SET NULL (paid_account_id)",
    )
    op.create_index("ix_invoices_paid_account_id", "invoices", ["paid_account_id"])


def downgrade() -> None:
    op.drop_index("ix_invoices_paid_account_id", table_name="invoices")
    op.drop_constraint("fk_invoices_paid_account_id_accounts", "invoices", type_="foreignkey")
    op.drop_column("invoices", "paid_account_id")

"""Invoices linked to the transactions that paid them (S-28.1, architecture §10.4, §16).

- `payment_links` (per user, row-level security): an invoice and the card or bank transaction
  that paid it, with the amount allocated, the matching score and whether the engine linked it
  (`auto`) or only suggests it (`suggested`). Deleting either side deletes the link.

No grant to `app_admin`: the admin never sees transactions.

Revision ID: 0059
Revises: 0058
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0059"
down_revision: str | None = "0058"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "payment_links"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("txn_id", sa.Uuid(), nullable=False),
        sa.Column("allocated_amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("score", sa.Numeric(4, 3), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("status IN ('auto', 'suggested')", name=op.f("ck_payment_links_status")),
        sa.CheckConstraint("score >= 0 AND score <= 1", name=op.f("ck_payment_links_score")),
        sa.CheckConstraint("allocated_amount > 0", name=op.f("ck_payment_links_allocated_amount")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_payment_links_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id", "user_id"],
            ["invoices.id", "invoices.user_id"],
            name=op.f("fk_payment_links_invoice_id_invoices"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["txn_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name=op.f("fk_payment_links_txn_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payment_links")),
        sa.UniqueConstraint(
            "invoice_id", "txn_id", name=op.f("uq_payment_links_invoice_id_txn_id")
        ),
    )
    op.create_index(op.f("ix_payment_links_user_id_invoice_id"), TABLE, ["user_id", "invoice_id"])
    op.create_index(op.f("ix_payment_links_txn_id"), TABLE, ["txn_id"])
    grant_app_user(TABLE)
    enable_user_rls(TABLE)


def downgrade() -> None:
    disable_user_rls(TABLE)
    revoke_app_user(TABLE)
    op.drop_index(op.f("ix_payment_links_txn_id"), table_name=TABLE)
    op.drop_index(op.f("ix_payment_links_user_id_invoice_id"), table_name=TABLE)
    op.drop_table(TABLE)

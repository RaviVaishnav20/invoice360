"""Instalments, reversals and foreign currency on transactions (S-25.6, architecture §9.3, §16).

- `foreign_amount`, `foreign_currency`, `bank_fx_rate`, `fx_fee`: a row charged in another
  currency, as printed.
- `instalment_no`, `instalments_total`: "EPP 03/12" as printed.
- `txn_type`: what the transaction is (§9.4); S-25.6 sets only `instalment`, S-26.2 the rest.
- `instalment_of_id`: the purchase an instalment (or a plan's booking credit) belongs to.
- `reversal_of_id`: the charge a credit reverses.

Both links are same-user only (composite key); deleting the linked row clears the link and nothing
else. The table already has row-level security and no `app_admin` grant.

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0054"
down_revision: str | None = "0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TXN_TYPES = (
    "purchase",
    "refund",
    "own_transfer",
    "card_payment",
    "salary",
    "income_other",
    "interest",
    "fee",
    "cash_withdrawal",
    "wallet_topup",
    "instalment",
    "investment",
    "sent_to_others",
)

CHECKS = {
    "instalment_of": "instalment_of_id <> id",
    "reversal_of": "reversal_of_id <> id",
    "txn_type": "txn_type IN (" + ", ".join(f"'{t}'" for t in TXN_TYPES) + ")",
    "foreign_currency": "foreign_currency ~ '^[A-Z]{3}$'",
    "foreign_amount_currency": "(foreign_amount IS NULL) = (foreign_currency IS NULL)",
    "foreign_amount_positive": "foreign_amount > 0",
    "bank_fx_rate_positive": "bank_fx_rate > 0",
    "fx_fee": "fx_fee >= 0",
    "instalment_no": "instalment_no >= 1 AND instalment_no <= instalments_total",
}
LINKS = ("instalment_of_id", "reversal_of_id")


def upgrade() -> None:
    op.add_column("transactions", sa.Column("foreign_amount", sa.Numeric(14, 2), nullable=True))
    op.add_column("transactions", sa.Column("foreign_currency", sa.String(3), nullable=True))
    op.add_column("transactions", sa.Column("bank_fx_rate", sa.Numeric(24, 12), nullable=True))
    op.add_column("transactions", sa.Column("fx_fee", sa.Numeric(14, 2), nullable=True))
    op.add_column("transactions", sa.Column("instalment_no", sa.Integer(), nullable=True))
    op.add_column("transactions", sa.Column("instalments_total", sa.Integer(), nullable=True))
    op.add_column("transactions", sa.Column("txn_type", sa.String(20), nullable=True))
    for column in LINKS:
        op.add_column("transactions", sa.Column(column, sa.Uuid(), nullable=True))
        op.create_foreign_key(
            f"fk_transactions_{column}_transactions",
            "transactions",
            "transactions",
            [column, "user_id"],
            ["id", "user_id"],
            ondelete=f"SET NULL ({column})",
        )
        op.create_index(f"ix_transactions_{column}", "transactions", [column])
    for name, condition in CHECKS.items():
        op.create_check_constraint(op.f(f"ck_transactions_{name}"), "transactions", condition)


def downgrade() -> None:
    for name in CHECKS:
        op.drop_constraint(op.f(f"ck_transactions_{name}"), "transactions", type_="check")
    for column in LINKS:
        op.drop_index(f"ix_transactions_{column}", table_name="transactions")
        op.drop_constraint(
            f"fk_transactions_{column}_transactions", "transactions", type_="foreignkey"
        )
        op.drop_column("transactions", column)
    for column in (
        "txn_type",
        "instalments_total",
        "instalment_no",
        "fx_fee",
        "bank_fx_rate",
        "foreign_currency",
        "foreign_amount",
    ):
        op.drop_column("transactions", column)

"""Loans from bank statements (S-34.19, architecture §9.4, §10.1, §16).

- `loans` (per user, row-level security): a loan found in the user's bank statements, or edited
  by them: lender, last 4 of the loan number, kind, start, amount, monthly payment, rate, and
  whether it is active or closed. No `admin_spending_*` view and no grant to `app_admin`: the
  admin never sees loans (§13).
- `transactions.txn_type` (and `merchant_rules.txn_type`) may now be `loan_disbursal` or
  `loan_payment`, and `transactions.excluded_reason` `loan`. `transactions.loan_id` links such a
  row to its loan; deleting the loan only forgets the link.

Revision ID: 0084
Revises: 0083
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0084"
down_revision: str | None = "0083"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LOANS = "loans"
TYPES = (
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
NEW_TYPES = ("loan_disbursal", "loan_payment")
REASONS = (
    "duplicate",
    "reversal",
    "instalment",
    "own_transfer",
    "card_payment",
    "investment",
    "probable_own_transfer",
    "payee",
)
NEW_REASONS = ("loan",)


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _checks(types: Sequence[str], reasons: Sequence[str]) -> None:
    user_types = [t for t in types if t != "instalment"]
    for table, name, condition in (
        ("transactions", "ck_transactions_txn_type", _in("txn_type", types)),
        ("transactions", "ck_transactions_excluded_reason", _in("excluded_reason", reasons)),
        ("merchant_rules", "ck_merchant_rules_txn_type", _in("txn_type", user_types)),
    ):
        op.drop_constraint(op.f(name), table, type_="check")
        op.create_check_constraint(op.f(name), table, condition)


def upgrade() -> None:
    op.create_table(
        LOANS,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("lender", sa.String(100), nullable=False),
        sa.Column("loan_last4", sa.String(4), nullable=True),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("amount", sa.Numeric(14, 2), nullable=True),
        sa.Column("monthly_payment", sa.Numeric(14, 2), nullable=True),
        sa.Column("rate", sa.Numeric(5, 2), nullable=True),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("closed_on", sa.Date(), nullable=True),
        sa.Column("closed_reason", sa.String(10), nullable=True),
        sa.Column("active_confirmed_on", sa.Date(), nullable=True),
        sa.Column(
            "match_keys",
            postgresql.ARRAY(sa.String(160)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "edited",
            postgresql.ARRAY(sa.String(32)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "kind IN ('personal', 'car', 'home', 'other')", name=op.f("ck_loans_kind")
        ),
        sa.CheckConstraint("status IN ('active', 'closed')", name=op.f("ck_loans_status")),
        sa.CheckConstraint(
            "closed_reason IN ('paid_off', 'final_row', 'user')",
            name=op.f("ck_loans_closed_reason"),
        ),
        sa.CheckConstraint(
            "(status = 'closed') = (closed_reason IS NOT NULL)", name=op.f("ck_loans_closed_set")
        ),
        sa.CheckConstraint("loan_last4 ~ '^[0-9]{4}$'", name=op.f("ck_loans_loan_last4")),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_loans_currency")),
        sa.CheckConstraint("amount > 0", name=op.f("ck_loans_amount_positive")),
        sa.CheckConstraint("monthly_payment > 0", name=op.f("ck_loans_monthly_payment_positive")),
        sa.CheckConstraint("rate >= 0 AND rate < 100", name=op.f("ck_loans_rate")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_loans_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_loans")),
        sa.UniqueConstraint("id", "user_id", name="uq_loans_id_user_id"),
    )
    op.create_index("ix_loans_user_id", LOANS, ["user_id"])
    grant_app_user(LOANS)
    enable_user_rls(LOANS)

    op.add_column("transactions", sa.Column("loan_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_transactions_loan_id_loans",
        "transactions",
        LOANS,
        ["loan_id", "user_id"],
        ["id", "user_id"],
        ondelete="SET NULL (loan_id)",
    )
    op.create_index("ix_transactions_loan_id", "transactions", ["loan_id"])
    _checks((*TYPES, *NEW_TYPES), (*REASONS, *NEW_REASONS))


def downgrade() -> None:
    # Rows of the new types go back to unknown, so the old checks hold; classifying again types
    # them as before.
    op.execute(
        "UPDATE transactions SET txn_type = NULL, txn_type_source = NULL, spend_status = NULL, "
        "excluded_reason = NULL WHERE txn_type IN ('loan_disbursal', 'loan_payment') "
        "OR excluded_reason = 'loan'"
    )
    op.execute("DELETE FROM merchant_rules WHERE txn_type IN ('loan_disbursal', 'loan_payment')")
    _checks(TYPES, REASONS)
    op.drop_index("ix_transactions_loan_id", table_name="transactions")
    op.drop_constraint("fk_transactions_loan_id_loans", "transactions", type_="foreignkey")
    op.drop_column("transactions", "loan_id")
    disable_user_rls(LOANS)
    revoke_app_user(LOANS)
    op.drop_table(LOANS)

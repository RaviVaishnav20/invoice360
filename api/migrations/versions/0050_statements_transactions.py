"""Statements and transactions (S-25.2, architecture §9.3, §13, §16).

- `statements` (per user, row-level security): one per document; the header as printed, the type
  it was read with and what each page gave.
- `transactions` (per user, row-level security): one per printed row, with its AED amount and rate.
- No `admin_spending_*` view and no grant to `app_admin`: the admin never sees statements.

Revision ID: 0050
Revises: 0049
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0050"
down_revision: str | None = "0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MONEY = sa.Numeric(14, 2)


def _timestamp(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "statements",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=True),
        sa.Column("account_type", sa.String(16), nullable=False),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("period_start", sa.Date(), nullable=True),
        sa.Column("period_end", sa.Date(), nullable=True),
        sa.Column("opening_balance", MONEY, nullable=True),
        sa.Column("closing_balance", MONEY, nullable=True),
        sa.Column("total_debits", MONEY, nullable=True),
        sa.Column("total_credits", MONEY, nullable=True),
        sa.Column("statement_date", sa.Date(), nullable=True),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("previous_balance", MONEY, nullable=True),
        sa.Column("total_due", MONEY, nullable=True),
        sa.Column("minimum_due", MONEY, nullable=True),
        sa.Column("credit_limit", MONEY, nullable=True),
        sa.Column("purchases", MONEY, nullable=True),
        sa.Column("payments", MONEY, nullable=True),
        sa.Column("fees_and_interest", MONEY, nullable=True),
        sa.Column(
            "account_fields",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column(
            "pages", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False
        ),
        sa.Column("type_key", sa.String(100), nullable=True),
        sa.Column("type_version_id", sa.Uuid(), nullable=True),
        sa.Column("check_status", sa.String(16), nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.CheckConstraint(
            "account_type IN ('bank_account', 'credit_card')",
            name=op.f("ck_statements_account_type"),
        ),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_statements_currency")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_statements_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["document_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_statements_document_id_documents",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["account_id", "user_id"],
            ["accounts.id", "accounts.user_id"],
            name="fk_statements_account_id_accounts",
        ),
        sa.ForeignKeyConstraint(
            ["type_version_id"],
            ["invoice_type_versions.id"],
            name=op.f("fk_statements_type_version_id_invoice_type_versions"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_statements")),
        sa.UniqueConstraint("id", "user_id", name="uq_statements_id_user_id"),
        sa.UniqueConstraint("document_id", name="uq_statements_document_id"),
    )
    op.create_index(
        "ix_statements_user_id_account_id_period_end",
        "statements",
        ["user_id", "account_id", "period_end"],
    )
    grant_app_user("statements")
    enable_user_rls("statements")

    op.create_table(
        "transactions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("statement_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=True),
        sa.Column("row_no", sa.Integer(), nullable=False),
        sa.Column("page_no", sa.Integer(), nullable=False),
        sa.Column("txn_date", sa.Date(), nullable=True),
        sa.Column("post_date", sa.Date(), nullable=True),
        sa.Column("description_raw", sa.Text(), nullable=True),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("direction", sa.String(6), nullable=False),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("fx_rate", sa.Numeric(24, 12), nullable=True),
        sa.Column("amount_aed", MONEY, nullable=True),
        sa.Column("balance_after", MONEY, nullable=True),
        sa.Column("reference", sa.String(100), nullable=True),
        _timestamp("created_at"),
        sa.CheckConstraint(
            "direction IN ('debit', 'credit')", name=op.f("ck_transactions_direction")
        ),
        sa.CheckConstraint("amount > 0", name=op.f("ck_transactions_amount_positive")),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_transactions_currency")),
        sa.CheckConstraint("row_no >= 1", name=op.f("ck_transactions_row_no")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_transactions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["statement_id", "user_id"],
            ["statements.id", "statements.user_id"],
            name="fk_transactions_statement_id_statements",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["account_id", "user_id"],
            ["accounts.id", "accounts.user_id"],
            name="fk_transactions_account_id_accounts",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_transactions")),
        sa.UniqueConstraint("id", "user_id", name="uq_transactions_id_user_id"),
        sa.UniqueConstraint("statement_id", "row_no", name="uq_transactions_statement_id_row_no"),
    )
    op.create_index(
        "ix_transactions_user_id_account_id_txn_date",
        "transactions",
        ["user_id", "account_id", "txn_date"],
    )
    grant_app_user("transactions")
    enable_user_rls("transactions")


def downgrade() -> None:
    disable_user_rls("transactions")
    revoke_app_user("transactions")
    op.drop_table("transactions")
    disable_user_rls("statements")
    revoke_app_user("statements")
    op.drop_table("statements")

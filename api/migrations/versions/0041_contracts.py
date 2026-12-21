"""Service contracts (S-21.4, architecture §11, §13, §16).

- `contracts` (per user, row-level security): the terms read from a contract document, one row per
  document. Never spending.
- `contract_corrections` (per user, row-level security): a user's changes to a contract's terms.
- `users.notify_contract_end`: the contract reminders preference, on by default.
- `admin_spending_contracts`: what an admin's "view as" may see of a contract: provider, service,
  plan, fee and dates. Never the account or contract number, the notice or early-termination
  terms, or the document.

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.config import APP_ADMIN_ROLE
from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ADMIN_CONTRACTS = """
    SELECT c.id, c.user_id, c.merchant_id, c.provider, c.service, c.plan,
           c.fee, c.currency, c.fee_aed, c.fee_period, c.start_date, c.end_date
    FROM contracts c
    JOIN documents d ON d.id = c.document_id AND d.user_id = c.user_id
    WHERE d.status = 'processed'
"""


def _timestamps() -> list[sa.Column[object]]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("notify_contract_end", sa.Boolean(), server_default=sa.true(), nullable=False),
    )
    op.create_table(
        "contracts",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("merchant_id", sa.Uuid(), nullable=True),
        sa.Column("provider", sa.String(200), nullable=True),
        sa.Column("service", sa.String(16), nullable=True),
        sa.Column("plan", sa.String(200), nullable=True),
        sa.Column("fee", sa.Numeric(14, 2), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("fee_period", sa.String(16), nullable=True),
        sa.Column("fx_rate", sa.Numeric(24, 12), nullable=True),
        sa.Column("fee_aed", sa.Numeric(14, 2), nullable=True),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("min_term_months", sa.Integer(), nullable=True),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("end_date_estimated", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("notice_days", sa.Integer(), nullable=True),
        sa.Column("auto_renews", sa.Boolean(), nullable=True),
        sa.Column("early_termination_fee", sa.Numeric(14, 2), nullable=True),
        sa.Column("account_last4", sa.String(4), nullable=True),
        sa.Column("prompt_version", sa.String(100), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "service IS NULL OR service IN ('mobile', 'internet', 'tv', 'bundle', 'gym', 'other')",
            name=op.f("ck_contracts_service"),
        ),
        sa.CheckConstraint(
            "fee_period IS NULL OR fee_period IN ('monthly', 'quarterly', 'yearly', 'other')",
            name=op.f("ck_contracts_fee_period"),
        ),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_contracts_currency")),
        sa.CheckConstraint("account_last4 ~ '^[0-9]{4}$'", name=op.f("ck_contracts_account_last4")),
        sa.CheckConstraint(
            "min_term_months >= 0 AND min_term_months <= 120",
            name=op.f("ck_contracts_min_term_months"),
        ),
        sa.CheckConstraint(
            "notice_days >= 0 AND notice_days <= 365", name=op.f("ck_contracts_notice_days")
        ),
        sa.CheckConstraint("fee >= 0", name=op.f("ck_contracts_fee")),
        sa.CheckConstraint(
            "early_termination_fee >= 0", name=op.f("ck_contracts_early_termination_fee")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_contracts_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["document_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_contracts_document_id_documents",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["merchant_id"],
            ["merchants.id"],
            name=op.f("fk_contracts_merchant_id_merchants"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_contracts")),
        sa.UniqueConstraint("document_id", name="uq_contracts_document_id"),
        sa.UniqueConstraint("id", "user_id", name="uq_contracts_id_user_id"),
    )
    op.create_index("ix_contracts_user_id_end_date", "contracts", ["user_id", "end_date"])
    op.create_index("ix_contracts_merchant_id", "contracts", ["merchant_id"])
    grant_app_user("contracts")
    enable_user_rls("contracts")

    op.create_table(
        "contract_corrections",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("contract_id", sa.Uuid(), nullable=False),
        sa.Column("field_path", sa.String(64), nullable=False),
        sa.Column("old_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("new_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("field_path <> ''", name=op.f("ck_contract_corrections_field_path")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_contract_corrections_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["contract_id", "user_id"],
            ["contracts.id", "contracts.user_id"],
            name="fk_contract_corrections_contract_id_contracts",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_contract_corrections")),
    )
    op.create_index(
        "ix_contract_corrections_contract_id_at", "contract_corrections", ["contract_id", "at"]
    )
    grant_app_user("contract_corrections")
    enable_user_rls("contract_corrections")

    op.execute(f"CREATE VIEW admin_spending_contracts AS {_ADMIN_CONTRACTS}")
    op.execute(f"GRANT SELECT ON admin_spending_contracts TO {APP_ADMIN_ROLE}")


def downgrade() -> None:
    op.execute("DROP VIEW admin_spending_contracts")
    disable_user_rls("contract_corrections")
    revoke_app_user("contract_corrections")
    op.drop_table("contract_corrections")
    disable_user_rls("contracts")
    revoke_app_user("contracts")
    op.drop_table("contracts")
    op.drop_column("users", "notify_contract_end")

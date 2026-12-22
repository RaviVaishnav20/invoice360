"""Probable own transfers and payees (S-27.3, architecture §10.1, §10.2, §16).

- `transfer_prompts` (per user, row-level security): a debit that looks like a transfer to the
  user's own account with no other side yet, the other account's bank and last 4 as the
  description names them, and whether the user added that account. Deleting the transaction
  deletes it; deleting the account only forgets which it was.
- `payees` (per user, row-level security): a name, the pattern that finds their transactions, a
  kind (own, family, friend, merchant) and whether money sent to them counts as spend.
- `transactions.txn_type_source` may now be `user` ("Not mine"), and `excluded_reason`
  `probable_own_transfer` or `payee`; the column grows to 24 characters to hold the first.

No grant to `app_admin`: the admin never sees transfers or payees.

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0058"
down_revision: str | None = "0057"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PROMPTS = "transfer_prompts"
PAYEES = "payees"
SOURCE_CHECK = "ck_transactions_txn_type_source"
REASON_CHECK = "ck_transactions_excluded_reason"
SOURCES = ("rule", "ai", "pair")
REASONS = ("duplicate", "reversal", "instalment", "own_transfer", "card_payment", "investment")
NEW_REASONS = ("probable_own_transfer", "payee")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _checks(sources: Sequence[str], reasons: Sequence[str]) -> None:
    op.drop_constraint(op.f(SOURCE_CHECK), "transactions", type_="check")
    op.create_check_constraint(op.f(SOURCE_CHECK), "transactions", _in("txn_type_source", sources))
    op.drop_constraint(op.f(REASON_CHECK), "transactions", type_="check")
    op.create_check_constraint(op.f(REASON_CHECK), "transactions", _in("excluded_reason", reasons))


def upgrade() -> None:
    op.alter_column(
        "transactions",
        "excluded_reason",
        type_=sa.String(24),
        existing_type=sa.String(16),
        existing_nullable=True,
    )
    _checks((*SOURCES, "user"), (*REASONS, *NEW_REASONS))

    op.create_table(
        PROMPTS,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("txn_id", sa.Uuid(), nullable=False),
        sa.Column("bank", sa.String(100), nullable=True),
        sa.Column("last4", sa.String(4), nullable=True),
        sa.Column("account_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            _in("status", ("open", "added")), name=op.f("ck_transfer_prompts_status")
        ),
        sa.CheckConstraint("last4 ~ '^[0-9]{4}$'", name=op.f("ck_transfer_prompts_last4")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_transfer_prompts_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["txn_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name=op.f("fk_transfer_prompts_txn_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name=op.f("fk_transfer_prompts_account_id_accounts"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_transfer_prompts")),
        sa.UniqueConstraint("txn_id", name=op.f("uq_transfer_prompts_txn_id")),
    )
    op.create_index(op.f("ix_transfer_prompts_user_id"), PROMPTS, ["user_id"])
    grant_app_user(PROMPTS)
    enable_user_rls(PROMPTS)

    op.create_table(
        PAYEES,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("pattern", sa.String(255), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("counts_as_spend", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            _in("kind", ("own", "family", "friend", "merchant")), name=op.f("ck_payees_kind")
        ),
        sa.CheckConstraint("pattern <> ''", name=op.f("ck_payees_pattern")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_payees_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payees")),
        sa.UniqueConstraint("user_id", "pattern", name=op.f("uq_payees_user_id_pattern")),
    )
    grant_app_user(PAYEES)
    enable_user_rls(PAYEES)


def downgrade() -> None:
    for table in (PAYEES, PROMPTS):
        disable_user_rls(table)
        revoke_app_user(table)
    op.drop_table(PAYEES)
    op.drop_index(op.f("ix_transfer_prompts_user_id"), table_name=PROMPTS)
    op.drop_table(PROMPTS)
    # The user's "Not mine" and the new reasons have nothing to fall back to: worked out again.
    op.execute(
        "UPDATE transactions SET txn_type = NULL, txn_type_source = NULL, category_id = NULL, "
        "spend_status = NULL, excluded_reason = NULL WHERE txn_type_source = 'user'"
    )
    op.execute(
        "UPDATE transactions SET spend_status = NULL, excluded_reason = NULL "
        "WHERE excluded_reason IN ('probable_own_transfer', 'payee')"
    )
    _checks(SOURCES, REASONS)
    op.alter_column(
        "transactions",
        "excluded_reason",
        type_=sa.String(16),
        existing_type=sa.String(24),
        existing_nullable=True,
    )

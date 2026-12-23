"""The user's own transaction choices (S-29.3, architecture §10.1, §16).

- `transactions.category_source`: `user` when the user picked the row's category; classifying
  again keeps it. Null when the rules, the cache or the AI gave it.
- `merchant_rules` (per user, row-level security): "Always treat this merchant as…". A merchant's
  normalised name (`pattern`, as `app.statements.classify.merchant_pattern` gives it), the name
  the user saw, and the type and/or category to give the user's rows of that merchant. Read
  before the shared rules and caches whenever the user's rows are classified.

No grant to `app_admin`: the admin never sees transactions or how they are classified.

Revision ID: 0064
Revises: 0063
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0064"
down_revision: str | None = "0063"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RULES = "merchant_rules"
# Every type but `instalment`, which only the instalment finder (S-25.6) gives.
RULE_TYPES = (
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
    "investment",
    "sent_to_others",
)


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.add_column("transactions", sa.Column("category_source", sa.String(8), nullable=True))
    op.create_check_constraint(
        op.f("ck_transactions_category_source"), "transactions", "category_source IN ('user')"
    )

    op.create_table(
        RULES,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("pattern", sa.String(255), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("txn_type", sa.String(20), nullable=True),
        sa.Column("category_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("pattern <> ''", name=op.f("ck_merchant_rules_pattern")),
        sa.CheckConstraint(_in("txn_type", RULE_TYPES), name=op.f("ck_merchant_rules_txn_type")),
        sa.CheckConstraint(
            "txn_type IS NOT NULL OR category_id IS NOT NULL",
            name=op.f("ck_merchant_rules_something"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_merchant_rules_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name=op.f("fk_merchant_rules_category_id_categories"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_merchant_rules")),
        sa.UniqueConstraint("user_id", "pattern", name=op.f("uq_merchant_rules_user_id_pattern")),
    )
    op.create_index(op.f("ix_merchant_rules_category_id"), RULES, ["category_id"])
    grant_app_user(RULES)
    enable_user_rls(RULES)


def downgrade() -> None:
    disable_user_rls(RULES)
    revoke_app_user(RULES)
    op.drop_index(op.f("ix_merchant_rules_category_id"), table_name=RULES)
    op.drop_table(RULES)
    op.drop_constraint(op.f("ck_transactions_category_source"), "transactions", type_="check")
    op.drop_column("transactions", "category_source")

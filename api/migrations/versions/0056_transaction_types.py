"""Transaction types, categories and spend status (S-26.2, architecture §9.4, §10.1, §16).

- `transactions.txn_type_source`: where `txn_type` came from (rule, ai).
- `transactions.category_id`: the spending category, from the type or the merchant.
- `transactions.spend_status`: how it counts (spend, refund, income, excluded), and
  `excluded_reason` when it is left out (duplicate, reversal, instalment, own_transfer,
  card_payment, investment). One is set exactly when the other says excluded.
- `merchant_categories` (global): a normalised merchant name → its spending category, from AI
  answers, so each merchant is asked about once. Read by every session, written only by an
  unscoped (system) one. It holds merchant names, never a user's id or a whole description.

`transactions` already has row-level security and no `app_admin` grant.

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_system_write_only, grant_app_user, revoke_app_user

revision: str = "0056"
down_revision: str | None = "0055"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "merchant_categories"
SOURCES = ("rule", "ai")
STATUSES = ("spend", "refund", "income", "excluded")
REASONS = ("duplicate", "reversal", "instalment", "own_transfer", "card_payment", "investment")

COLUMNS = (
    ("txn_type_source", sa.String(8)),
    ("spend_status", sa.String(8)),
    ("excluded_reason", sa.String(16)),
)


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


CHECKS = {
    "txn_type_source": _in("txn_type_source", SOURCES),
    "spend_status": _in("spend_status", STATUSES),
    "excluded_reason": _in("excluded_reason", REASONS),
    "excluded_reason_set": "(spend_status = 'excluded') = (excluded_reason IS NOT NULL)",
}


def upgrade() -> None:
    for name, type_ in COLUMNS:
        op.add_column("transactions", sa.Column(name, type_, nullable=True))
    op.add_column("transactions", sa.Column("category_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_transactions_category_id_categories"),
        "transactions",
        "categories",
        ["category_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_transactions_category_id"), "transactions", ["category_id"])
    for name, condition in CHECKS.items():
        op.create_check_constraint(op.f(f"ck_transactions_{name}"), "transactions", condition)
    # Instalments found before this story (S-25.6) came from its rules.
    op.execute("UPDATE transactions SET txn_type_source = 'rule' WHERE txn_type IS NOT NULL")

    op.create_table(
        TABLE,
        sa.Column("pattern", sa.String(255), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("prompt_version", sa.String(64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("pattern <> ''", name=op.f("ck_merchant_categories_pattern")),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name=op.f("fk_merchant_categories_category_id_categories"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("pattern", name=op.f("pk_merchant_categories")),
    )
    op.create_index(op.f("ix_merchant_categories_category_id"), TABLE, ["category_id"])
    grant_app_user(TABLE)
    enable_system_write_only(TABLE)


def downgrade() -> None:
    disable_user_rls(TABLE)
    revoke_app_user(TABLE)
    op.drop_index(op.f("ix_merchant_categories_category_id"), table_name=TABLE)
    op.drop_table(TABLE)
    for name in CHECKS:
        op.drop_constraint(op.f(f"ck_transactions_{name}"), "transactions", type_="check")
    op.drop_index(op.f("ix_transactions_category_id"), table_name="transactions")
    op.drop_constraint(
        op.f("fk_transactions_category_id_categories"), "transactions", type_="foreignkey"
    )
    op.drop_column("transactions", "category_id")
    for name, _ in reversed(COLUMNS):
        op.drop_column("transactions", name)

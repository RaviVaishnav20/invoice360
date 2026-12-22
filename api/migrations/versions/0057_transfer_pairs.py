"""Transfers between the user's own accounts (S-27.1, architecture §10.2, §16).

- `transfer_pairs` (per user, row-level security): a debit in one of the user's accounts and the
  credit it became in another, with the pair's kind (own_transfer, card_payment; cross_currency
  and exchange_house come with S-27.2) and what the move cost (`cost_aed`, S-27.2). A row is in
  one pair at most; deleting either side deletes the pair.
- `transactions.txn_type_source` may now be `pair`: the type came from the row's pair.

No grant to `app_admin`: the admin never sees transfers.

Revision ID: 0057
Revises: 0056
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0057"
down_revision: str | None = "0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "transfer_pairs"
KINDS = ("own_transfer", "card_payment", "cross_currency", "exchange_house")
SOURCE_CHECK = "ck_transactions_txn_type_source"


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.drop_constraint(op.f(SOURCE_CHECK), "transactions", type_="check")
    op.create_check_constraint(
        op.f(SOURCE_CHECK), "transactions", _in("txn_type_source", ("rule", "ai", "pair"))
    )

    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("debit_txn_id", sa.Uuid(), nullable=False),
        sa.Column("credit_txn_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("cost_aed", sa.Numeric(14, 2), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("debit_txn_id <> credit_txn_id", name=op.f("ck_transfer_pairs_sides")),
        sa.CheckConstraint(_in("kind", KINDS), name=op.f("ck_transfer_pairs_kind")),
        sa.CheckConstraint("cost_aed >= 0", name=op.f("ck_transfer_pairs_cost_aed")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_transfer_pairs_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["debit_txn_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name=op.f("fk_transfer_pairs_debit_txn_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["credit_txn_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name=op.f("fk_transfer_pairs_credit_txn_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_transfer_pairs")),
        sa.UniqueConstraint("debit_txn_id", name=op.f("uq_transfer_pairs_debit_txn_id")),
        sa.UniqueConstraint("credit_txn_id", name=op.f("uq_transfer_pairs_credit_txn_id")),
    )
    op.create_index(op.f("ix_transfer_pairs_user_id"), TABLE, ["user_id"])
    grant_app_user(TABLE)
    enable_user_rls(TABLE)


def downgrade() -> None:
    disable_user_rls(TABLE)
    revoke_app_user(TABLE)
    op.drop_index(op.f("ix_transfer_pairs_user_id"), table_name=TABLE)
    op.drop_table(TABLE)
    # Rows typed by a pair have no other source to fall back to: they are typed again.
    op.execute(
        "UPDATE transactions SET txn_type = NULL, txn_type_source = NULL, spend_status = NULL, "
        "excluded_reason = NULL WHERE txn_type_source = 'pair'"
    )
    op.drop_constraint(op.f(SOURCE_CHECK), "transactions", type_="check")
    op.create_check_constraint(
        op.f(SOURCE_CHECK), "transactions", _in("txn_type_source", ("rule", "ai"))
    )

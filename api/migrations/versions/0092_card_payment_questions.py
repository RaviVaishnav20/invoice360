"""Card payment questions (S-36.5, REVIEW.md M4, architecture §10.2).

- `card_payment_questions` (per user, row-level security): a debit typed as a purchase and a
  credit of the same amount the same or the next day worded as a card payment or a transfer, with
  nothing on the debit side to say so. The purchase keeps counting until the user answers: `yes`
  pairs the two rows (`kind`), `no` keeps the purchase and never asks again. Deleting either
  transaction deletes it.

No grant to `app_admin`: the admin never sees transfers or card payments (§13).

Revision ID: 0092
Revises: 0091
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0092"
down_revision: str | None = "0091"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "card_payment_questions"
STATUSES = ("open", "yes", "no")
KINDS = ("own_transfer", "card_payment", "cross_currency", "exchange_house")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("debit_txn_id", sa.Uuid(), nullable=False),
        sa.Column("credit_txn_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(_in("status", STATUSES), name=op.f("ck_card_payment_questions_status")),
        sa.CheckConstraint(_in("kind", KINDS), name=op.f("ck_card_payment_questions_kind")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_card_payment_questions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["debit_txn_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name=op.f("fk_card_payment_questions_debit_txn_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["credit_txn_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name=op.f("fk_card_payment_questions_credit_txn_id_transactions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_card_payment_questions")),
        sa.UniqueConstraint(
            "debit_txn_id", "credit_txn_id", name=op.f("uq_card_payment_questions_debit_txn_id")
        ),
    )
    op.create_index(op.f("ix_card_payment_questions_user_id"), TABLE, ["user_id"])
    grant_app_user(TABLE)
    enable_user_rls(TABLE)


def downgrade() -> None:
    disable_user_rls(TABLE)
    revoke_app_user(TABLE)
    op.drop_index(op.f("ix_card_payment_questions_user_id"), table_name=TABLE)
    op.drop_table(TABLE)

"""Balance checks and statement review (S-25.3, architecture §9.3, §16).

- `statements.checks`: every statement-level check that ran, with what was printed and expected.
- `transactions.check` and `expected_balance`: the row's running-balance check.
- `transactions.amount_page_no`: the page a row's amount is printed on, so a page's totals can be
  checked again after an edit. Existing rows take the page they start on.
- `statement_corrections` (per user, row-level security): a user's changes on the review screen.
  No grant to `app_admin`: the admin never sees statements.

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0051"
down_revision: str | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "statements",
        sa.Column(
            "checks", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False
        ),
    )
    op.add_column("transactions", sa.Column("amount_page_no", sa.Integer(), nullable=True))
    op.execute("UPDATE transactions SET amount_page_no = page_no")
    op.alter_column("transactions", "amount_page_no", nullable=False)
    op.add_column("transactions", sa.Column("check", sa.String(8), nullable=True))
    op.add_column("transactions", sa.Column("expected_balance", sa.Numeric(14, 2), nullable=True))
    op.create_check_constraint(
        op.f("ck_transactions_amount_page_no"), "transactions", "amount_page_no >= page_no"
    )
    op.create_check_constraint(
        op.f("ck_transactions_check"), "transactions", "\"check\" IN ('ok', 'failed', 'none')"
    )

    op.create_table(
        "statement_corrections",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("statement_id", sa.Uuid(), nullable=False),
        sa.Column("field_path", sa.String(64), nullable=False),
        sa.Column("old_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("new_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("field_path <> ''", name=op.f("ck_statement_corrections_field_path")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_statement_corrections_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["statement_id", "user_id"],
            ["statements.id", "statements.user_id"],
            name="fk_statement_corrections_statement_id_statements",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_statement_corrections")),
    )
    op.create_index(
        "ix_statement_corrections_statement_id_at",
        "statement_corrections",
        ["statement_id", "at"],
    )
    grant_app_user("statement_corrections")
    enable_user_rls("statement_corrections")


def downgrade() -> None:
    disable_user_rls("statement_corrections")
    revoke_app_user("statement_corrections")
    op.drop_table("statement_corrections")
    op.drop_constraint(op.f("ck_transactions_check"), "transactions", type_="check")
    op.drop_constraint(op.f("ck_transactions_amount_page_no"), "transactions", type_="check")
    op.drop_column("transactions", "expected_balance")
    op.drop_column("transactions", "check")
    op.drop_column("transactions", "amount_page_no")
    op.drop_column("statements", "checks")

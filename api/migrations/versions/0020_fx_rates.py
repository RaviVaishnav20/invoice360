"""Exchange rates (S-12.1, architecture §6.2).

`fx_rates`: one rate per currency, date and source. `ecb` rows are the ECB reference rates as
published (units per 1 EUR); `manual` rows are entered by the admin (AED per 1 unit). Global
reference data: every session reads it, only an unscoped (system) session writes it.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_system_write_only, grant_app_user, revoke_app_user

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "fx_rates"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("rate_date", sa.Date(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("rate", sa.Numeric(precision=20, scale=10), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_fx_rates_currency")),
        sa.CheckConstraint("currency <> 'AED'", name=op.f("ck_fx_rates_not_aed")),
        sa.CheckConstraint("source IN ('ecb', 'manual')", name=op.f("ck_fx_rates_source")),
        sa.CheckConstraint("rate > 0", name=op.f("ck_fx_rates_positive")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fx_rates")),
    )
    op.create_index(
        "uq_fx_rates_currency_date_source",
        TABLE,
        ["currency", "rate_date", "source"],
        unique=True,
    )
    grant_app_user(TABLE)
    enable_system_write_only(TABLE)


def downgrade() -> None:
    disable_user_rls(TABLE)
    revoke_app_user(TABLE)
    op.drop_index("uq_fx_rates_currency_date_source", table_name=TABLE)
    op.drop_table(TABLE)

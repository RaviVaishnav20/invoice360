"""Merchant names from bank descriptions (S-26.1, architecture §9.4, §16).

- `transactions.channel`: how it was paid, as the description shows (pos, upi, neft, imps, rtgs,
  atm).
- `transactions.merchant`, `merchant_location`, `merchant_city`, `merchant_country`: the merchant
  read from the description, and `merchant_source`, how its name was found (rule, alias, ai, text,
  none).
- `transactions.upi_vpa`, `channel_ref`: a UPI payee's VPA and the bank's reference for the
  payment (UPI RRN, NEFT/IMPS/RTGS UTR), as printed in the description.
- `merchant_aliases` (global): a normalised merchant text → the merchant's name and location, from
  AI answers, so each text is asked about once. Read by every session, written only by an unscoped
  (system) one. It holds merchant names, never a user's id or a whole description.

`transactions` already has row-level security and no `app_admin` grant.

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_system_write_only, grant_app_user, revoke_app_user

revision: str = "0055"
down_revision: str | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ALIASES = "merchant_aliases"
CHANNELS = ("pos", "upi", "neft", "imps", "rtgs", "atm")
SOURCES = ("rule", "alias", "ai", "text", "none")

COLUMNS = (
    ("channel", sa.String(8)),
    ("merchant", sa.String(255)),
    ("merchant_location", sa.String(255)),
    ("merchant_city", sa.String(100)),
    ("merchant_country", sa.String(2)),
    ("merchant_source", sa.String(8)),
    ("upi_vpa", sa.String(255)),
    ("channel_ref", sa.String(64)),
)
CHECKS = {
    "channel": "channel IN (" + ", ".join(f"'{c}'" for c in CHANNELS) + ")",
    "merchant_source": "merchant_source IN (" + ", ".join(f"'{s}'" for s in SOURCES) + ")",
    "merchant_country": "merchant_country ~ '^[A-Z]{2}$'",
}


def upgrade() -> None:
    for name, type_ in COLUMNS:
        op.add_column("transactions", sa.Column(name, type_, nullable=True))
    for name, condition in CHECKS.items():
        op.create_check_constraint(op.f(f"ck_transactions_{name}"), "transactions", condition)

    op.create_table(
        ALIASES,
        sa.Column("pattern", sa.String(255), nullable=False),
        sa.Column("merchant", sa.String(255), nullable=True),
        sa.Column("location", sa.String(255), nullable=True),
        sa.Column("prompt_version", sa.String(64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("pattern <> ''", name=op.f("ck_merchant_aliases_pattern")),
        sa.PrimaryKeyConstraint("pattern", name=op.f("pk_merchant_aliases")),
    )
    grant_app_user(ALIASES)
    enable_system_write_only(ALIASES)


def downgrade() -> None:
    disable_user_rls(ALIASES)
    revoke_app_user(ALIASES)
    op.drop_table(ALIASES)
    for name in CHECKS:
        op.drop_constraint(op.f(f"ck_transactions_{name}"), "transactions", type_="check")
    for name, _ in reversed(COLUMNS):
        op.drop_column("transactions", name)

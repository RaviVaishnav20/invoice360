"""Statement spend in an admin's "view as" (S-29.4, architecture §13).

- `admin_spending_ledger`: the spend ledger's lines (S-29.1, `spend_ledger`) as the admin may see
  them, so the Overview, Insights, Recurring and Trips count the same spend in "view as" as the
  user sees: invoices, their FX and bank fees, statement-only spend and unaccounted cash.
  Columns: `kind`, `id` (the line's source row), `user_id`, `invoice_id`, `day`, `aed`, `currency`,
  `amount`, `merchant_id`, `merchant` (the cleaned merchant name a statement row gives),
  `category_id`, `country`, `created_at` and `payment_type`: card, bank, wallet or cash, and
  nothing more. Never the account, card digits, balance, description or statement.
  The cost of a cross-currency transfer between the user's own accounts counts in totals, but as
  an `fx_fee` line (a bank fee) with no invoice, so the admin never learns a transfer exists.
  Income, transfers, savings, investments and money sent to others are never ledger lines.
- `admin_spending_trip_items` gains `line_id`: a statement-only item's ledger line, so a trip
  shows the same items to the admin as to the user (the items the user took out stay hidden).
- `admin_spending_categories` gains `default_purchase_nature`, which decides whether a statement
  row is a meal (Insights' dining).

`spend_ledger` is `security_invoker`, so its tables are checked against the role running the query
even when another view reads it: `app_admin` would need grants on `transactions` and `accounts`.
So `admin_spending_ledger` doesn't read `spend_ledger`: it is built from its stored definition
(`pg_get_viewdef`), and like every admin view it runs as its owner, which owns the tables (no
row-level security). `app_admin` still has no grant on `spend_ledger`, `accounts`, `statements`,
`transactions` or any other base table. A migration that replaces `spend_ledger` must rebuild
`admin_spending_ledger` the same way (`tests/test_admin_spending.py` checks they agree).

Revision ID: 0065
Revises: 0064
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.config import APP_ADMIN_ROLE

revision: str = "0065"
down_revision: str | None = "0064"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# An account's type as the admin may see it (as 0061 maps it for an invoice's paying account).
_ACCOUNT_PAYMENT_TYPE = """
    CASE WHEN a.type IN ('credit_card', 'debit_card') THEN 'card'
         WHEN a.type = 'wallet' THEN 'wallet'
         WHEN a.type IS NOT NULL THEN 'bank' END
"""

_LEDGER = """
    SELECT CASE WHEN l.kind = 'transfer_cost' THEN 'fx_fee' ELSE l.kind END AS kind,
           l.id, l.user_id, l.invoice_id, l.day, l.aed, l.currency, l.amount, l.merchant_id,
           l.merchant, l.category_id, l.country, l.created_at,
           CASE WHEN l.kind IN ('invoice', 'fx_fee') THEN ai.payment_type
                WHEN l.kind = 'cash' THEN 'cash'
                ELSE {payment_type} END AS payment_type
    FROM ({ledger}) l
    LEFT JOIN admin_spending_invoices ai ON ai.id = l.invoice_id AND ai.user_id = l.user_id
    LEFT JOIN transactions t ON l.kind IN ('statement', 'transfer_cost')
                            AND t.id = l.txn_id AND t.user_id = l.user_id
    LEFT JOIN accounts a ON a.id = t.account_id AND a.user_id = t.user_id
"""

# As 0062 left it (a merged migration is never edited, so its text is copied).
_TRIP_ITEMS_0062 = """
    SELECT i.id, i.user_id, i.trip_id, i.invoice_id, i.role
    FROM trip_items i
    WHERE NOT i.excluded
      AND i.invoice_id IS NOT NULL
"""
_TRIP_ITEMS = """
    SELECT i.id, i.user_id, i.trip_id, i.invoice_id, i.role, i.txn_id AS line_id
    FROM trip_items i
    WHERE NOT i.excluded
"""
# As 0027 left it.
_CATEGORIES_0027 = "SELECT c.id, c.parent_id, c.name, c.position FROM categories c"
_CATEGORIES = (
    "SELECT c.id, c.parent_id, c.name, c.position, c.default_purchase_nature FROM categories c"
)


def _admin_ledger() -> str:
    """The admin ledger's query, from `spend_ledger` as the database holds it now."""
    definition = op.get_bind().scalar(sa.text("SELECT pg_get_viewdef('spend_ledger'::regclass)"))
    ledger = str(definition).strip().removesuffix(";")
    return _LEDGER.format(ledger=ledger, payment_type=_ACCOUNT_PAYMENT_TYPE)


def upgrade() -> None:
    op.execute(f"CREATE VIEW admin_spending_ledger AS {_admin_ledger()}")
    op.execute(f"GRANT SELECT ON admin_spending_ledger TO {APP_ADMIN_ROLE}")
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_trip_items AS {_TRIP_ITEMS}")
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_categories AS {_CATEGORIES}")


def downgrade() -> None:
    # A view can't lose columns with CREATE OR REPLACE: rebuild them.
    for name, query in (
        ("admin_spending_categories", _CATEGORIES_0027),
        ("admin_spending_trip_items", _TRIP_ITEMS_0062),
    ):
        op.execute(f"DROP VIEW {name}")
        op.execute(f"CREATE VIEW {name} AS {query}")
        op.execute(f"GRANT SELECT ON {name} TO {APP_ADMIN_ROLE}")
    op.execute("DROP VIEW admin_spending_ledger")

"""Views for the Recurring tab during admin "view as" (S-21.1, architecture §12, §13).

The Recurring tab is a spending tab, so an admin viewing as a user sees it, read as `app_admin`
from `admin_spending_*` views only:

- `admin_spending_line_items` gains `product_id` (the matched product). It goes at the end, as
  `CREATE OR REPLACE VIEW` requires.
- `admin_spending_products` (global): id, name and unit of each product. Never the aliases.
- `admin_spending_recurring_products`: the products each user buys regularly: how many days, the
  average gap and the first and last day. What someone buys and how often is spending data.

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-21
"""

from collections.abc import Sequence

from alembic import op

from app.config import APP_ADMIN_ROLE

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_LINE_ITEMS_0032 = """
    SELECT l.id, l.user_id, l.invoice_id, l.line_no, l.description_raw,
           l.qty, l.unit, l.unit_price, l.line_total, l.tax_rate, l.tax_amount,
           l.category_id, l.purchase_nature, l.created_at
    FROM line_items l
    JOIN admin_spending_invoices i ON i.id = l.invoice_id AND i.user_id = l.user_id
"""
_LINE_ITEMS = """
    SELECT l.id, l.user_id, l.invoice_id, l.line_no, l.description_raw,
           l.qty, l.unit, l.unit_price, l.line_total, l.tax_rate, l.tax_amount,
           l.category_id, l.purchase_nature, l.created_at,
           l.product_id
    FROM line_items l
    JOIN admin_spending_invoices i ON i.id = l.invoice_id AND i.user_id = l.user_id
"""
_NEW_VIEWS: dict[str, str] = {
    "admin_spending_products": "SELECT p.id, p.name, p.unit FROM products p",
    "admin_spending_recurring_products": """
        SELECT r.id, r.user_id, r.product_id, r.purchases, r.avg_gap_days, r.gap_cv,
               r.first_bought_on, r.last_bought_on
        FROM recurring_products r
    """,
}


def upgrade() -> None:
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_line_items AS {_LINE_ITEMS}")
    for name, query in _NEW_VIEWS.items():
        op.execute(f"CREATE VIEW {name} AS {query}")
        op.execute(f"GRANT SELECT ON {name} TO {APP_ADMIN_ROLE}")


def downgrade() -> None:
    for name in reversed(_NEW_VIEWS):
        op.execute(f"DROP VIEW {name}")
    # A view can't lose columns with CREATE OR REPLACE: rebuild it as 0032 left it.
    op.execute("DROP VIEW admin_spending_line_items")
    op.execute(f"CREATE VIEW admin_spending_line_items AS {_LINE_ITEMS_0032}")
    op.execute(f"GRANT SELECT ON admin_spending_line_items TO {APP_ADMIN_ROLE}")

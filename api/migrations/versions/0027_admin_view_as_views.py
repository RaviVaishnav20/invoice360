"""Views for admin "view as" (S-15.2, architecture §13).

A view-as request runs entirely as `app_admin`, which reads only `admin_spending_*` views. So that
the user's Overview and Invoices can be shown from them:

- `admin_spending_invoices` gains `invoice_no`, `order_no`, `category` (the invoice's category
  label, `extras->>'category'`, never the rest of the extras) and `source` (the upload channel).
  New columns go at the end, as `CREATE OR REPLACE VIEW` requires.
- Three views over global reference tables, so names and rates are read as `app_admin` too:
  `admin_spending_merchants` (id, name, country), `admin_spending_categories` (id, parent,
  name, position) and `admin_spending_fx_rates` (the rate rows the display currency uses).

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-20
"""

from collections.abc import Sequence

from alembic import op

from app.config import APP_ADMIN_ROLE

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INVOICES_0026 = """
    SELECT i.id, i.user_id, i.document_id, i.merchant_id,
           coalesce(i.date, (d.created_at AT TIME ZONE 'UTC')::date) AS spend_day,
           i.date, i.doc_kind, i.country, i.currency,
           i.subtotal, i.tax_total, i.discount, i.shipping, i.grand_total,
           i.fx_rate, i.grand_total_aed, i.payment_method,
           d.status AS document_status, d.created_at AS uploaded_at,
           i.review_status, i.created_at
    FROM invoices i
    JOIN documents d ON d.id = i.document_id AND d.user_id = i.user_id
    WHERE d.status IN ('processed', 'needs_review')
"""
_INVOICES = """
    SELECT i.id, i.user_id, i.document_id, i.merchant_id,
           coalesce(i.date, (d.created_at AT TIME ZONE 'UTC')::date) AS spend_day,
           i.date, i.doc_kind, i.country, i.currency,
           i.subtotal, i.tax_total, i.discount, i.shipping, i.grand_total,
           i.fx_rate, i.grand_total_aed, i.payment_method,
           d.status AS document_status, d.created_at AS uploaded_at,
           i.review_status, i.created_at,
           i.invoice_no, i.order_no, i.extras ->> 'category' AS category,
           d.source_channel AS source, i.reviewed_at
    FROM invoices i
    JOIN documents d ON d.id = i.document_id AND d.user_id = i.user_id
    WHERE d.status IN ('processed', 'needs_review')
"""
_LINE_ITEMS_0026 = """
    SELECT l.id, l.user_id, l.invoice_id, l.line_no, l.description_raw,
           l.qty, l.unit, l.unit_price, l.line_total, l.tax_rate, l.tax_amount,
           l.category_id, l.purchase_nature, l.created_at
    FROM line_items l
    JOIN admin_spending_invoices i ON i.id = l.invoice_id AND i.user_id = l.user_id
"""
_GLOBAL_VIEWS: dict[str, str] = {
    "admin_spending_merchants": "SELECT m.id, m.name, m.country FROM merchants m",
    "admin_spending_categories": "SELECT c.id, c.parent_id, c.name, c.position FROM categories c",
    "admin_spending_fx_rates": "SELECT r.rate_date, r.currency, r.source, r.rate FROM fx_rates r",
}


def _create(name: str, query: str) -> None:
    op.execute(f"CREATE VIEW {name} AS {query}")
    op.execute(f"GRANT SELECT ON {name} TO {APP_ADMIN_ROLE}")


def upgrade() -> None:
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_invoices AS {_INVOICES}")
    for name, query in _GLOBAL_VIEWS.items():
        _create(name, query)


def downgrade() -> None:
    for name in reversed(_GLOBAL_VIEWS):
        op.execute(f"DROP VIEW {name}")
    # A view can't lose columns with CREATE OR REPLACE: rebuild both as 0026 made them.
    op.execute("DROP VIEW admin_spending_line_items")
    op.execute("DROP VIEW admin_spending_invoices")
    _create("admin_spending_invoices", _INVOICES_0026)
    _create("admin_spending_line_items", _LINE_ITEMS_0026)

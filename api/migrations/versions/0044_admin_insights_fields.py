"""Fields the Insights tab needs during "view as" (S-23.1).

- `admin_spending_invoices` gains `restaurant_tip` and `restaurant_service_charge`: a restaurant
  bill's printed tip and service charge (`invoices.extras.category_fields`,
  `schemas/categories/restaurant.v1.json`), as printed text. They are part of what a meal cost,
  which is spending data. Each is filled only for an invoice whose category is `restaurant`; other
  category fields stay hidden, as in 0040. New columns go at the end, as `CREATE OR REPLACE VIEW`
  requires.
- `admin_spending_merchants` gains `platform` (Amazon, Uber…), for the platform comparison across
  countries.

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-21
"""

from collections.abc import Sequence

from alembic import op

from app.config import APP_ADMIN_ROLE

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INVOICES_COLUMNS_0040 = """
    SELECT i.id, i.user_id, i.document_id, i.merchant_id,
           coalesce(i.date, (d.created_at AT TIME ZONE 'UTC')::date) AS spend_day,
           i.date, i.doc_kind, i.country, i.currency,
           i.subtotal, i.tax_total, i.discount, i.shipping, i.grand_total,
           i.fx_rate, i.grand_total_aed, i.payment_method,
           d.status AS document_status, d.created_at AS uploaded_at,
           i.review_status, i.created_at,
           i.invoice_no, i.order_no, i.extras ->> 'category' AS category,
           d.source_channel AS source, i.reviewed_at,
           i.counts_in_totals, i.linked_invoice_id,
           CASE WHEN i.extras ->> 'category' = 'subscription'
                THEN i.extras -> 'category_fields' ->> 'service' END AS subscription_service,
           CASE WHEN i.extras ->> 'category' = 'subscription'
                THEN i.extras -> 'category_fields' ->> 'plan' END AS subscription_plan,
           CASE WHEN i.extras ->> 'category' = 'subscription'
                THEN i.extras -> 'category_fields' ->> 'period' END AS subscription_period,
           CASE WHEN i.extras ->> 'category' = 'subscription'
                THEN i.extras -> 'category_fields' ->> 'renewal_date' END
               AS subscription_renewal_date"""
_FROM = """
    FROM invoices i
    JOIN documents d ON d.id = i.document_id AND d.user_id = i.user_id
    WHERE d.status IN ('processed', 'needs_review')
"""
_INVOICES_0040 = _INVOICES_COLUMNS_0040 + _FROM
_INVOICES = (
    _INVOICES_COLUMNS_0040
    + """,
           CASE WHEN i.extras ->> 'category' = 'restaurant'
                THEN i.extras -> 'category_fields' ->> 'tip' END AS restaurant_tip,
           CASE WHEN i.extras ->> 'category' = 'restaurant'
                THEN i.extras -> 'category_fields' ->> 'service_charge' END
               AS restaurant_service_charge"""
    + _FROM
)
_LINE_ITEMS = """
    SELECT l.id, l.user_id, l.invoice_id, l.line_no, l.description_raw,
           l.qty, l.unit, l.unit_price, l.line_total, l.tax_rate, l.tax_amount,
           l.category_id, l.purchase_nature, l.created_at,
           l.product_id, l.pack_size, l.pack_unit
    FROM line_items l
    JOIN admin_spending_invoices i ON i.id = l.invoice_id AND i.user_id = l.user_id
"""
_MERCHANTS_0027 = "SELECT m.id, m.name, m.country FROM merchants m"
_MERCHANTS = "SELECT m.id, m.name, m.country, m.platform FROM merchants m"


def _create(name: str, query: str) -> None:
    op.execute(f"CREATE VIEW {name} AS {query}")
    op.execute(f"GRANT SELECT ON {name} TO {APP_ADMIN_ROLE}")


def upgrade() -> None:
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_invoices AS {_INVOICES}")
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_merchants AS {_MERCHANTS}")


def downgrade() -> None:
    # A view can't lose columns with CREATE OR REPLACE: rebuild them as 0040 left them.
    op.execute("DROP VIEW admin_spending_merchants")
    _create("admin_spending_merchants", _MERCHANTS_0027)
    op.execute("DROP VIEW admin_spending_line_items")
    op.execute("DROP VIEW admin_spending_invoices")
    _create("admin_spending_invoices", _INVOICES_0040)
    _create("admin_spending_line_items", _LINE_ITEMS)

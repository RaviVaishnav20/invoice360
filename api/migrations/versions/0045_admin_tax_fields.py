"""GST parts for the Tax paid view during "view as" (S-23.2).

`admin_spending_invoices` gains `gst_cgst`, `gst_sgst`, `gst_igst` and `gst_cess`: the GST parts an
Indian tax invoice prints (`invoices.extras.type_fields`, e.g.
`schemas/types/amazon.in.tax_invoice`), as printed text. Tax paid is part of what a purchase cost,
which is spending data; the other type fields (GSTINs, place of supply) stay hidden. New columns go
at the end, as `CREATE OR REPLACE VIEW` requires.

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import op

from app.config import APP_ADMIN_ROLE

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The view as 0044 left it (a merged migration is never edited, so its text is copied).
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
_INVOICES_COLUMNS_0044 = (
    _INVOICES_COLUMNS_0040
    + """,
           CASE WHEN i.extras ->> 'category' = 'restaurant'
                THEN i.extras -> 'category_fields' ->> 'tip' END AS restaurant_tip,
           CASE WHEN i.extras ->> 'category' = 'restaurant'
                THEN i.extras -> 'category_fields' ->> 'service_charge' END
               AS restaurant_service_charge"""
)
_INVOICES_0044 = _INVOICES_COLUMNS_0044 + _FROM
_INVOICES = (
    _INVOICES_COLUMNS_0044
    + """,
           i.extras -> 'type_fields' ->> 'cgst' AS gst_cgst,
           i.extras -> 'type_fields' ->> 'sgst' AS gst_sgst,
           i.extras -> 'type_fields' ->> 'igst' AS gst_igst,
           i.extras -> 'type_fields' ->> 'cess' AS gst_cess"""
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


def upgrade() -> None:
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_invoices AS {_INVOICES}")


def downgrade() -> None:
    # A view can't lose columns with CREATE OR REPLACE: rebuild it, and the view on top of it.
    op.execute("DROP VIEW admin_spending_line_items")
    op.execute("DROP VIEW admin_spending_invoices")
    for name, query in (
        ("admin_spending_invoices", _INVOICES_0044),
        ("admin_spending_line_items", _LINE_ITEMS),
    ):
        op.execute(f"CREATE VIEW {name} AS {query}")
        op.execute(f"GRANT SELECT ON {name} TO {APP_ADMIN_ROLE}")

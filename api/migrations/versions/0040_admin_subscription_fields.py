"""Subscription fields on the admin invoices view, for the Recurring tab during "view as" (S-21.3).

The subscriptions list needs each subscription bill's service, plan, period and printed renewal
date (`invoices.extras.category_fields`, `schemas/categories/subscription.v1.json`). They describe
what was bought and when it renews, which is spending data. Other category fields stay hidden (a
utility bill's `account_last4` is an account detail, architecture §13), so each column is filled
only for an invoice whose category is `subscription`. New columns go at the end, as
`CREATE OR REPLACE VIEW` requires.

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-21
"""

from collections.abc import Sequence

from alembic import op

from app.config import APP_ADMIN_ROLE

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INVOICES_0032 = """
    SELECT i.id, i.user_id, i.document_id, i.merchant_id,
           coalesce(i.date, (d.created_at AT TIME ZONE 'UTC')::date) AS spend_day,
           i.date, i.doc_kind, i.country, i.currency,
           i.subtotal, i.tax_total, i.discount, i.shipping, i.grand_total,
           i.fx_rate, i.grand_total_aed, i.payment_method,
           d.status AS document_status, d.created_at AS uploaded_at,
           i.review_status, i.created_at,
           i.invoice_no, i.order_no, i.extras ->> 'category' AS category,
           d.source_channel AS source, i.reviewed_at,
           i.counts_in_totals, i.linked_invoice_id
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
               AS subscription_renewal_date
    FROM invoices i
    JOIN documents d ON d.id = i.document_id AND d.user_id = i.user_id
    WHERE d.status IN ('processed', 'needs_review')
"""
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
    # A view can't lose columns with CREATE OR REPLACE: rebuild both as 0039 left them.
    op.execute("DROP VIEW admin_spending_line_items")
    op.execute("DROP VIEW admin_spending_invoices")
    for name, query in (
        ("admin_spending_invoices", _INVOICES_0032),
        ("admin_spending_line_items", _LINE_ITEMS),
    ):
        op.execute(f"CREATE VIEW {name} AS {query}")
        op.execute(f"GRANT SELECT ON {name} TO {APP_ADMIN_ROLE}")

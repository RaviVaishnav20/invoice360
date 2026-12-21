"""Order screenshots replaced by their invoice (S-18.1, architecture §7, §16).

- `invoices.counts_in_totals`: whether the invoice counts in spending. False for an order
  screenshot once the real invoice of the same order has arrived.
- `invoices.linked_invoice_id`: the invoice that replaced it (later also refunds and payment
  proofs, S-18.2). Kept null if that invoice is deleted; the app counts the screenshot again then.
- `admin_spending_invoices` gains `counts_in_totals` and `linked_invoice_id`, so "view as" leaves
  replaced screenshots out of totals like the user's own view. New columns go at the end, as
  `CREATE OR REPLACE VIEW` requires.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.config import APP_ADMIN_ROLE

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INVOICES_0027 = """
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
           i.counts_in_totals, i.linked_invoice_id
    FROM invoices i
    JOIN documents d ON d.id = i.document_id AND d.user_id = i.user_id
    WHERE d.status IN ('processed', 'needs_review')
"""
_LINE_ITEMS = """
    SELECT l.id, l.user_id, l.invoice_id, l.line_no, l.description_raw,
           l.qty, l.unit, l.unit_price, l.line_total, l.tax_rate, l.tax_amount,
           l.category_id, l.purchase_nature, l.created_at
    FROM line_items l
    JOIN admin_spending_invoices i ON i.id = l.invoice_id AND i.user_id = l.user_id
"""


def upgrade() -> None:
    op.add_column(
        "invoices",
        sa.Column("counts_in_totals", sa.Boolean(), server_default="true", nullable=False),
    )
    op.add_column("invoices", sa.Column("linked_invoice_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_invoices_linked_invoice_id_invoices",
        "invoices",
        "invoices",
        ["linked_invoice_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_invoices_linked_invoice_id", "invoices", ["linked_invoice_id"])
    op.create_index("ix_invoices_user_id_order_no", "invoices", ["user_id", "order_no"])
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_invoices AS {_INVOICES}")


def downgrade() -> None:
    # A view can't lose columns with CREATE OR REPLACE: rebuild both as 0027 left them.
    op.execute("DROP VIEW admin_spending_line_items")
    op.execute("DROP VIEW admin_spending_invoices")
    for name, query in (
        ("admin_spending_invoices", _INVOICES_0027),
        ("admin_spending_line_items", _LINE_ITEMS),
    ):
        op.execute(f"CREATE VIEW {name} AS {query}")
        op.execute(f"GRANT SELECT ON {name} TO {APP_ADMIN_ROLE}")
    op.drop_index("ix_invoices_user_id_order_no", table_name="invoices")
    op.drop_index("ix_invoices_linked_invoice_id", table_name="invoices")
    op.drop_constraint("fk_invoices_linked_invoice_id_invoices", "invoices", type_="foreignkey")
    op.drop_column("invoices", "linked_invoice_id")
    op.drop_column("invoices", "counts_in_totals")

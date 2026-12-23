"""Payment type for "view as", and the missing-invoice nudge preference (S-28.3).

- `invoices.paid_by_type`: card, bank or wallet, the type of the account whose transaction paid
  the invoice (its oldest paying link, `auto` or `user`). The matching engine keeps it
  (`app.matching.paid_with.refresh_payment_types`); filled here for the links made so far.
- `admin_spending_invoices` gains `payment_type`: card, bank, wallet or cash, and nothing more
  (architecture §13: the admin sees the payment type only, never the account, card digits or the
  transaction). It is `paid_by_type`, else what the printed payment method stands for, else null.
  It reads only `invoices`: no admin view reads accounts, statements or transactions. The new
  column goes at the end, as `CREATE OR REPLACE VIEW` requires.
- `users.notify_missing_invoice`: the user's switch for the nudge about a large electronics or
  appliance charge with no invoice; on by default.

Revision ID: 0061
Revises: 0060
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.config import APP_ADMIN_ROLE

revision: str = "0061"
down_revision: str | None = "0060"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The view as 0045 left it (a merged migration is never edited, so its text is copied).
_INVOICES_COLUMNS_0045 = """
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
               AS subscription_renewal_date,
           CASE WHEN i.extras ->> 'category' = 'restaurant'
                THEN i.extras -> 'category_fields' ->> 'tip' END AS restaurant_tip,
           CASE WHEN i.extras ->> 'category' = 'restaurant'
                THEN i.extras -> 'category_fields' ->> 'service_charge' END
               AS restaurant_service_charge,
           i.extras -> 'type_fields' ->> 'cgst' AS gst_cgst,
           i.extras -> 'type_fields' ->> 'sgst' AS gst_sgst,
           i.extras -> 'type_fields' ->> 'igst' AS gst_igst,
           i.extras -> 'type_fields' ->> 'cess' AS gst_cess"""
_FROM = """
    FROM invoices i
    JOIN documents d ON d.id = i.document_id AND d.user_id = i.user_id
    WHERE d.status IN ('processed', 'needs_review')
"""
_INVOICES_0045 = _INVOICES_COLUMNS_0045 + _FROM
# card, bank, wallet or cash: the account that paid (stored on the invoice), else the printed
# payment method. Reads only `invoices`.
_PAYMENT_TYPE = """,
           coalesce(
               i.paid_by_type,
               CASE lower(i.payment_method)
                    WHEN 'card' THEN 'card'
                    WHEN 'cash' THEN 'cash'
                    WHEN 'cod' THEN 'cash'
                    WHEN 'upi' THEN 'bank'
                    WHEN 'bank_transfer' THEN 'bank'
                    WHEN 'wallet' THEN 'wallet' END
           ) AS payment_type"""
# The type of each paid invoice's oldest paying link's account, for the invoices linked so far.
_BACKFILL = """
    UPDATE invoices i SET paid_by_type = paid.type
    FROM (
        SELECT DISTINCT ON (pl.invoice_id) pl.invoice_id,
               CASE WHEN a.type IN ('credit_card', 'debit_card') THEN 'card'
                    WHEN a.type = 'wallet' THEN 'wallet'
                    ELSE 'bank' END AS type
        FROM payment_links pl
        JOIN transactions t ON t.id = pl.txn_id AND t.user_id = pl.user_id
        JOIN accounts a ON a.id = t.account_id AND a.user_id = t.user_id
        WHERE pl.status IN ('auto', 'user')
        ORDER BY pl.invoice_id, coalesce(t.txn_date, t.post_date), t.id
    ) paid
    WHERE i.id = paid.invoice_id
"""
_INVOICES = "".join((_INVOICES_COLUMNS_0045, _PAYMENT_TYPE, _FROM))
_LINE_ITEMS = """
    SELECT l.id, l.user_id, l.invoice_id, l.line_no, l.description_raw,
           l.qty, l.unit, l.unit_price, l.line_total, l.tax_rate, l.tax_amount,
           l.category_id, l.purchase_nature, l.created_at,
           l.product_id, l.pack_size, l.pack_unit
    FROM line_items l
    JOIN admin_spending_invoices i ON i.id = l.invoice_id AND i.user_id = l.user_id
"""


def upgrade() -> None:
    op.add_column("invoices", sa.Column("paid_by_type", sa.String(8), nullable=True))
    op.create_check_constraint(
        "paid_by_type", "invoices", "paid_by_type IN ('card', 'bank', 'wallet')"
    )
    op.execute(_BACKFILL)
    op.add_column(
        "users",
        sa.Column("notify_missing_invoice", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_invoices AS {_INVOICES}")


def downgrade() -> None:
    # A view can't lose columns with CREATE OR REPLACE: rebuild it, and the view on top of it.
    op.execute("DROP VIEW admin_spending_line_items")
    op.execute("DROP VIEW admin_spending_invoices")
    for name, query in (
        ("admin_spending_invoices", _INVOICES_0045),
        ("admin_spending_line_items", _LINE_ITEMS),
    ):
        op.execute(f"CREATE VIEW {name} AS {query}")
        op.execute(f"GRANT SELECT ON {name} TO {APP_ADMIN_ROLE}")
    op.drop_column("users", "notify_missing_invoice")
    op.drop_column("invoices", "paid_by_type")

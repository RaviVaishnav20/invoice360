"""Admin spending views, readable only by `app_admin` (S-15.1, architecture §13).

The views are owned by app_owner, which bypasses row-level security, so they show every user's
rows. They carry spending data only:

- `admin_spending_invoices`: invoices whose document is `processed` or `needs_review`, with their
  spend day (the invoice date, or the UTC day the document was uploaded, as on the Overview),
  amounts, currency, rate, merchant, country and payment type. Never the card's last digits, the
  extraction answer, the validation results or the type extras.
- `admin_spending_line_items`: the lines of those invoices: description, amounts, tax, category
  and purchase type. Never their extras.
- `admin_spending_documents`: id, owner, status and upload time of each document. Never the
  filename, file type, size, hash or content.

`app_admin` (which can't log in) gets SELECT on these views and nothing else. The API switches to
it for one transaction with `SET LOCAL ROLE app_admin` (`app.admin.spending`); `app_user` may do
that but doesn't inherit its grants (`app.db_roles`).

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-20
"""

from collections.abc import Sequence

from alembic import op

from app.config import APP_ADMIN_ROLE

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_VIEWS: dict[str, str] = {
    "admin_spending_invoices": """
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
    """,
    "admin_spending_line_items": """
        SELECT l.id, l.user_id, l.invoice_id, l.line_no, l.description_raw,
               l.qty, l.unit, l.unit_price, l.line_total, l.tax_rate, l.tax_amount,
               l.category_id, l.purchase_nature, l.created_at
        FROM line_items l
        JOIN admin_spending_invoices i ON i.id = l.invoice_id AND i.user_id = l.user_id
    """,
    "admin_spending_documents": """
        SELECT d.id, d.user_id, d.status, d.created_at
        FROM documents d
    """,
}


def upgrade() -> None:
    for name, query in _VIEWS.items():
        op.execute(f"CREATE VIEW {name} AS {query}")
        op.execute(f"GRANT SELECT ON {name} TO {APP_ADMIN_ROLE}")


def downgrade() -> None:
    for name in reversed(_VIEWS):
        op.execute(f"DROP VIEW {name}")

"""Pack sizes on the admin line-items view, for price trends during "view as" (S-21.2, §11, §13).

A product's price per litre, kg or piece needs each line's pack size (`pack_size`, `pack_unit`,
S-19.1). They describe what was bought, which is spending data, so `admin_spending_line_items`
gains both, at the end as `CREATE OR REPLACE VIEW` requires.

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-21
"""

from collections.abc import Sequence

from alembic import op

from app.config import APP_ADMIN_ROLE

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_LINE_ITEMS_0038 = """
    SELECT l.id, l.user_id, l.invoice_id, l.line_no, l.description_raw,
           l.qty, l.unit, l.unit_price, l.line_total, l.tax_rate, l.tax_amount,
           l.category_id, l.purchase_nature, l.created_at,
           l.product_id
    FROM line_items l
    JOIN admin_spending_invoices i ON i.id = l.invoice_id AND i.user_id = l.user_id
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
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_line_items AS {_LINE_ITEMS}")


def downgrade() -> None:
    # A view can't lose columns with CREATE OR REPLACE: rebuild it as 0038 left it.
    op.execute("DROP VIEW admin_spending_line_items")
    op.execute(f"CREATE VIEW admin_spending_line_items AS {_LINE_ITEMS_0038}")
    op.execute(f"GRANT SELECT ON admin_spending_line_items TO {APP_ADMIN_ROLE}")

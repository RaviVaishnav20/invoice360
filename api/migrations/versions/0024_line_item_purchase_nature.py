"""Line-item purchase type (S-13.3, architecture §11).

- `line_items.purchase_nature`: durable, consumable, dining, service, travel or fee (or NULL for an
  item without a category), set by `app.categorise.nature`.
- Existing items are filled in from their category's default. Under Electronics or Appliances an
  item worth less than AED 500 (the default of `DURABLE_MIN_AED`) becomes consumable. A different
  setting applies from the next time an item's category or amount changes.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NATURES = ("durable", "consumable", "dining", "service", "travel", "fee")

_BACKFILL = """
WITH RECURSIVE roots AS (
    SELECT id, id AS root_id FROM categories WHERE parent_id IS NULL
    UNION ALL
    SELECT c.id, r.root_id FROM categories c JOIN roots r ON c.parent_id = r.id
)
UPDATE line_items li
SET purchase_nature = CASE
    WHEN lower(root.name) IN ('electronics', 'appliances')
         AND COALESCE(li.line_total, li.qty * li.unit_price)
             * CASE WHEN i.currency = 'AED' THEN 1 ELSE i.fx_rate END < 500
    THEN 'consumable'
    ELSE c.default_purchase_nature
END
FROM categories c, roots r, categories root, invoices i
WHERE c.id = li.category_id
  AND r.id = c.id
  AND root.id = r.root_id
  AND i.id = li.invoice_id
  AND i.user_id = li.user_id
"""


def upgrade() -> None:
    natures = ", ".join(f"'{n}'" for n in NATURES)
    op.add_column("line_items", sa.Column("purchase_nature", sa.String(16), nullable=True))
    op.create_check_constraint(
        op.f("ck_line_items_purchase_nature"),
        "line_items",
        f"purchase_nature IS NULL OR purchase_nature IN ({natures})",
    )
    op.execute(_BACKFILL)


def downgrade() -> None:
    op.drop_constraint(op.f("ck_line_items_purchase_nature"), "line_items", type_="check")
    op.drop_column("line_items", "purchase_nature")

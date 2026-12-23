"""The spend ledger: every dirham counted once (S-29.1, architecture §10.1).

`spend_ledger` is a view with one row per line of spend. It is `security_invoker`, so the
row-level security of the tables it reads applies: `app_user` sees only the request's user's
lines. `app_admin` has no grant (an admin's "view as" reads the `admin_spending_*` views; S-29.4
adds statement spend to them). Kinds of line:

- `invoice`: an invoice that counts (its document `processed` or `needs_review`, counting in
  totals, with an AED amount) at its AED amount (the reference rate) on its spend day (its date,
  else the UTC day it was uploaded). Payment proofs with no invoice, cash receipts and refunds
  (stored negative) are invoices too. Categories come from its line items.
- `fx_fee`: "FX and bank fees" of an invoice paid by linked transactions (`payment_links` that pay:
  `auto` or `user`) in another currency. The AED actually charged for it less the part of the
  invoice those links cover at the reference rate, so the invoice and its fee add up to what was
  charged. A charge in the invoice's own currency exchanged nothing: it counts at the invoice's
  rate (its AED amount differs only by the day it was converted on), so it adds no fee. Dated on
  the invoice's spend day, under "Bank and transfer fees". It can be negative (a bank rate better
  than the reference rate).
- `statement`: a transaction that counts as spend or a refund (`spend_status`, which already
  leaves out repeats, reversals, instalments, own transfers, card payments, investments,
  probable own transfers and payees that don't count), less the part of it linked to invoices.
  Debits add, credits take away. Its category is the transaction's.
- `cash`: unaccounted cash (§10.3): each cash withdrawal's share of its month and currency's pool
  less the cash receipts drawn from it, in AED, under "Cash".
- `transfer_cost`: the cost of a cross-currency transfer between the user's own accounts
  (`transfer_pairs.cost_aed`, S-27.2), dated on the debit, under "Bank and transfer fees".

Income is never a line. Amounts are not rounded: readers round after summing.

A link covers its transaction's share of the invoice in the invoice's currency: the allocation
itself in the same currency, through the bank's printed foreign amount, else through the AED
amounts. Through the AED amounts it is inexact, so an invoice whose links cover all but
`FX_TOLERANCE` of it counts as fully paid (`MATCH_FX_TOLERANCE`'s default, as when the link was
made, `app.matching.manual`).

`trip_items` also gets `txn_id`, so statement-only spend can join a trip (S-22.3): an item is an
invoice or a transaction, never both. `admin_spending_trip_items` keeps showing invoice items only:
the admin never sees that a transaction exists (§13; S-29.4 adds statement spend to the views).

Revision ID: 0062
Revises: 0061
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.config import APP_ADMIN_ROLE, APP_USER_ROLE

revision: str = "0062"
down_revision: str | None = "0061"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FX_TOLERANCE = "0.04"

# As 0043 left it (a merged migration is never edited, so its text is copied).
_ADMIN_TRIP_ITEMS_0043 = """
    SELECT i.id, i.user_id, i.trip_id, i.invoice_id, i.role
    FROM trip_items i
    WHERE NOT i.excluded
"""
_ADMIN_TRIP_ITEMS = _ADMIN_TRIP_ITEMS_0043 + "      AND i.invoice_id IS NOT NULL\n"

_LEDGER = f"""
WITH counted AS (
    SELECT i.id, i.user_id, i.merchant_id, i.country, i.currency, i.grand_total,
           i.grand_total_aed AS aed,
           coalesce(i.date, (d.created_at AT TIME ZONE 'UTC')::date) AS day,
           i.created_at
    FROM invoices i
    JOIN documents d ON d.id = i.document_id AND d.user_id = i.user_id
    WHERE d.status IN ('processed', 'needs_review')
      AND i.counts_in_totals
      AND i.grand_total_aed IS NOT NULL
),
paying AS (
    SELECT pl.user_id, pl.invoice_id, pl.txn_id, pl.allocated_amount,
           -- In the invoice's own currency nothing was exchanged: the AED amounts differ only by
           -- the days they were converted on, so the link counts at the invoice's rate.
           CASE
               WHEN t.currency = c.currency THEN pl.allocated_amount * c.aed / c.grand_total
               ELSE pl.allocated_amount * abs(t.amount_aed) / abs(t.amount)
           END AS charged_aed,
           CASE
               WHEN t.currency = c.currency THEN pl.allocated_amount
               WHEN t.foreign_currency = c.currency AND t.foreign_amount <> 0
                   THEN pl.allocated_amount * abs(t.foreign_amount) / abs(t.amount)
               ELSE pl.allocated_amount * abs(t.amount_aed) * c.grand_total
                    / (abs(t.amount) * c.aed)
           END AS covered,
           coalesce(t.currency = c.currency
                    OR (t.foreign_currency = c.currency AND t.foreign_amount <> 0), false)
               AS exact
    FROM payment_links pl
    JOIN counted c ON c.id = pl.invoice_id AND c.user_id = pl.user_id
    JOIN transactions t ON t.id = pl.txn_id AND t.user_id = pl.user_id
    WHERE pl.status IN ('auto', 'user')
      AND t.spend_status = 'spend'
      AND t.direction = 'debit'
      AND t.amount <> 0
      AND t.amount_aed IS NOT NULL
      AND c.grand_total > 0
      AND c.aed > 0
),
paid AS (
    SELECT user_id, invoice_id, sum(charged_aed) AS charged_aed, sum(covered) AS covered,
           bool_and(exact) AS exact
    FROM paying
    GROUP BY user_id, invoice_id
),
allocated AS (
    SELECT user_id, txn_id, sum(allocated_amount) AS allocated
    FROM paying
    GROUP BY user_id, txn_id
),
fees AS (
    SELECT c.*,
           p.charged_aed - c.aed * CASE
               WHEN p.covered >= c.grand_total THEN 1
               WHEN NOT p.exact AND p.covered >= c.grand_total * (1 - {FX_TOLERANCE}) THEN 1
               ELSE p.covered / c.grand_total
           END AS fee
    FROM counted c
    JOIN paid p ON p.invoice_id = c.id AND p.user_id = c.user_id
),
statement_rows AS (
    SELECT t.*, coalesce(t.txn_date, t.post_date) AS day, a.country AS account_country,
           greatest(0, abs(t.amount) - coalesce(al.allocated, 0)) AS unlinked
    FROM transactions t
    LEFT JOIN accounts a ON a.id = t.account_id AND a.user_id = t.user_id
    LEFT JOIN allocated al ON al.txn_id = t.id AND al.user_id = t.user_id
    WHERE t.spend_status IN ('spend', 'refund')
      AND t.amount <> 0
      AND t.amount_aed IS NOT NULL
      AND coalesce(t.txn_date, t.post_date) IS NOT NULL
      AND NOT (t.txn_type = 'cash_withdrawal' AND t.direction = 'debit')
),
withdrawals AS (
    SELECT t.id, t.user_id, t.created_at, t.category_id, a.country,
           coalesce(t.txn_date, t.post_date) AS day,
           upper(CASE WHEN t.foreign_currency IS NOT NULL AND t.foreign_amount IS NOT NULL
                      THEN t.foreign_currency ELSE t.currency END) AS cash_currency,
           abs(CASE WHEN t.foreign_currency IS NOT NULL AND t.foreign_amount IS NOT NULL
                    THEN t.foreign_amount ELSE t.amount END) AS cash_amount,
           abs(t.amount_aed) AS aed
    FROM transactions t
    LEFT JOIN accounts a ON a.id = t.account_id AND a.user_id = t.user_id
    WHERE t.txn_type = 'cash_withdrawal'
      AND t.direction = 'debit'
      AND t.spend_status = 'spend'
      AND coalesce(t.txn_date, t.post_date) IS NOT NULL
      AND coalesce(t.foreign_currency, t.currency) IS NOT NULL
),
pools AS (
    SELECT user_id, date_trunc('month', day)::date AS month, cash_currency,
           sum(cash_amount) AS withdrawn
    FROM withdrawals
    GROUP BY user_id, date_trunc('month', day)::date, cash_currency
),
cash_receipts AS (
    SELECT i.user_id,
           date_trunc('month', coalesce(i.date, (d.created_at AT TIME ZONE 'UTC')::date))::date
               AS month,
           upper(i.currency) AS cash_currency, sum(i.grand_total) AS spent
    FROM invoices i
    JOIN documents d ON d.id = i.document_id AND d.user_id = i.user_id
    WHERE i.payment_method = 'cash'
      AND d.status IN ('processed', 'needs_review')
      AND i.counts_in_totals
      AND i.grand_total IS NOT NULL
      AND i.currency IS NOT NULL
    GROUP BY 1, 2, 3
),
cash AS (
    SELECT w.*,
           w.aed * (p.withdrawn - greatest(0, least(coalesce(r.spent, 0), p.withdrawn)))
               / p.withdrawn AS unaccounted
    FROM withdrawals w
    JOIN pools p ON p.user_id = w.user_id
                AND p.month = date_trunc('month', w.day)::date
                AND p.cash_currency = w.cash_currency
    LEFT JOIN cash_receipts r ON r.user_id = p.user_id
                             AND r.month = p.month
                             AND r.cash_currency = p.cash_currency
    WHERE w.aed IS NOT NULL AND p.withdrawn > 0
),
fee_category AS (
    SELECT id FROM categories WHERE parent_id IS NULL AND name = 'Bank and transfer fees'
),
cash_category AS (
    SELECT id FROM categories WHERE parent_id IS NULL AND name = 'Cash'
)
SELECT 'invoice'::text AS kind, c.id, c.user_id, c.id AS invoice_id, NULL::uuid AS txn_id,
       c.day, c.aed, c.currency, c.grand_total AS amount, c.merchant_id,
       NULL::text AS merchant, NULL::uuid AS category_id, c.country, c.created_at
FROM counted c
UNION ALL
SELECT 'fx_fee', f.id, f.user_id, f.id, NULL, f.day, f.fee, 'AED', f.fee, f.merchant_id,
       NULL, (SELECT id FROM fee_category), f.country, f.created_at
FROM fees f
WHERE round(f.fee, 2) <> 0  -- less than half a fil is no fee
UNION ALL
SELECT 'statement', s.id, s.user_id, NULL, s.id, s.day,
       CASE WHEN s.direction = 'debit' THEN 1 ELSE -1 END
           * abs(s.amount_aed) * s.unlinked / abs(s.amount),
       s.currency,
       CASE WHEN s.direction = 'debit' THEN 1 ELSE -1 END * s.unlinked,
       NULL, s.merchant, s.category_id,
       upper(coalesce(s.merchant_country, s.account_country)), s.created_at
FROM statement_rows s
WHERE s.unlinked > 0
UNION ALL
SELECT 'cash', w.id, w.user_id, NULL, w.id, w.day, w.unaccounted, 'AED', w.unaccounted, NULL,
       NULL, (SELECT id FROM cash_category), w.country, w.created_at
FROM cash w
WHERE w.unaccounted <> 0
UNION ALL
SELECT 'transfer_cost', tp.id, tp.user_id, NULL, tp.debit_txn_id,
       coalesce(t.txn_date, t.post_date), tp.cost_aed, 'AED', tp.cost_aed, NULL, NULL,
       (SELECT id FROM fee_category), a.country, tp.created_at
FROM transfer_pairs tp
JOIN transactions t ON t.id = tp.debit_txn_id AND t.user_id = tp.user_id
LEFT JOIN accounts a ON a.id = t.account_id AND a.user_id = t.user_id
WHERE tp.cost_aed > 0 AND coalesce(t.txn_date, t.post_date) IS NOT NULL
"""  # noqa: S608 - fixed text


def upgrade() -> None:
    op.execute(f"CREATE VIEW spend_ledger WITH (security_invoker = true) AS {_LEDGER}")
    op.execute(f"GRANT SELECT ON spend_ledger TO {APP_USER_ROLE}")

    op.add_column("trip_items", sa.Column("txn_id", sa.Uuid(), nullable=True))
    op.alter_column("trip_items", "invoice_id", nullable=True)
    op.create_foreign_key(
        "fk_trip_items_txn_id_transactions",
        "trip_items",
        "transactions",
        ["txn_id", "user_id"],
        ["id", "user_id"],
        ondelete="CASCADE",
    )
    op.create_unique_constraint("uq_trip_items_user_id_txn_id", "trip_items", ["user_id", "txn_id"])
    op.create_check_constraint(
        "invoice_or_txn", "trip_items", "(invoice_id IS NULL) <> (txn_id IS NULL)"
    )
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_trip_items AS {_ADMIN_TRIP_ITEMS}")


def downgrade() -> None:
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_trip_items AS {_ADMIN_TRIP_ITEMS_0043}")
    op.execute(f"GRANT SELECT ON admin_spending_trip_items TO {APP_ADMIN_ROLE}")
    op.execute("DELETE FROM trip_items WHERE txn_id IS NOT NULL")
    op.drop_constraint(op.f("ck_trip_items_invoice_or_txn"), "trip_items", type_="check")
    op.drop_constraint("uq_trip_items_user_id_txn_id", "trip_items", type_="unique")
    op.drop_constraint("fk_trip_items_txn_id_transactions", "trip_items", type_="foreignkey")
    op.alter_column("trip_items", "invoice_id", nullable=False)
    op.drop_column("trip_items", "txn_id")
    op.execute("DROP VIEW spend_ledger")

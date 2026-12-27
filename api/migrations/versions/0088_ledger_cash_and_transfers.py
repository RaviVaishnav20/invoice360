"""Cash receipts an account paid, and transfers to others, in the spend ledger (S-34.26).

- **Cash.** A receipt read as paid in cash draws down the month's cash pool. When a card or bank
  charge is linked to it, or the user picked the account that paid it ("Paid with"), no cash was
  spent: it no longer takes anything off "Cash (unaccounted)".
- **Transfers to others.** The confirmation of a transfer to somebody else (triage v8:
  `money_moved` is `transfer`) has no items to give it a category. Its `invoice` line now falls
  under "Transfers to others", as the same transfer's statement row does.

`spend_ledger` is replaced with the same columns, and `admin_spending_ledger` is rebuilt from its
new definition, as 0065 requires of a migration that replaces `spend_ledger`. The text is 0076's
(a merged migration is never edited), with those parts replaced.

Revision ID: 0088
Revises: 0087
Create Date: 2026-12-27
"""

import importlib.util
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

revision: str = "0088"
down_revision: str | None = "0087"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_HERE = Path(__file__).resolve().parent

_REPLACED = (
    (
        """           i.created_at
    FROM invoices i
    JOIN documents d ON d.id = i.document_id AND d.user_id = i.user_id
    WHERE d.status IN ('processed', 'needs_review')
      AND i.counts_in_totals
      AND i.grand_total_aed IS NOT NULL
""",
        """           i.created_at,
           coalesce(d.triage->>'money_moved' = 'transfer', false) AS is_transfer
    FROM invoices i
    JOIN documents d ON d.id = i.document_id AND d.user_id = i.user_id
    WHERE d.status IN ('processed', 'needs_review')
      AND i.counts_in_totals
      AND i.grand_total_aed IS NOT NULL
""",
    ),
    (
        """    WHERE i.payment_method = 'cash'
""",
        """    WHERE i.payment_method = 'cash'
      AND i.paid_account_id IS NULL
      AND NOT EXISTS (
          SELECT 1 FROM paying p WHERE p.invoice_id = i.id AND p.user_id = i.user_id
      )
""",
    ),
    (
        """       NULL::text AS merchant, NULL::uuid AS category_id, c.country, c.created_at
FROM counted c
""",
        """       NULL::text AS merchant,
       CASE WHEN c.is_transfer THEN (
           SELECT id FROM categories WHERE parent_id IS NULL AND name = 'Transfers to others'
       ) END AS category_id,
       c.country, c.created_at
FROM counted c
""",
    ),
)


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"migration_{name}", _HERE / f"{name}.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"migration {name} not found")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _ledger_0076() -> str:
    before = _load("0076_ledger_refund_links")
    text: str = before._ledger_0062().replace(before._ALLOCATED_0062, before._ALLOCATED)
    return text


def upgrade() -> None:
    ledger = _ledger_0076()
    for old, new in _REPLACED:
        if ledger.count(old) != 1:
            raise RuntimeError("0076's ledger text is not as expected")
        ledger = ledger.replace(old, new)
    _load("0076_ledger_refund_links")._replace(ledger)


def downgrade() -> None:
    _load("0076_ledger_refund_links")._replace(_ledger_0076())

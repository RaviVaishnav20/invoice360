"""The admin never sees money sent to others, or whom it went to (S-34.27, architecture §13).

Money sent to others counts in the user's own totals (§10.1), but is none of the admin's business.
Two things carry it, and both leave every admin view:

- a statement row typed `sent_to_others`: its line in `admin_spending_ledger`, and in a trip;
- the confirmation of a transfer (triage v8: `money_moved` is `transfer`), read as an invoice whose
  merchant is the payee: the invoice, its lines, its fees, its place in a trip, and the payee's
  name in `admin_spending_merchants` unless something the admin may see carries it too.

So the admin's totals are the user's less money sent to others. `spend_ledger` doesn't change.

A later migration that replaces `spend_ledger` must rebuild `admin_spending_ledger` with this
migration's `replace_admin_ledger`, not with 0065's or 0076's text, which would show these lines
again (`tests/test_admin_transfers.py` fails then).

Revision ID: 0089
Revises: 0088
Create Date: 2026-12-27
"""

import importlib.util
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

from alembic import op

revision: str = "0089"
down_revision: str | None = "0088"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_HERE = Path(__file__).resolve().parent

_NOT_A_TRANSFER = "      AND d.triage ->> 'money_moved' IS DISTINCT FROM 'transfer'\n"

# Every line of an invoice (its fees too) needs an invoice the admin can see.
_LEDGER_FILTER = """
    WHERE (l.invoice_id IS NULL OR ai.id IS NOT NULL)
      AND (l.kind <> 'statement' OR t.txn_type IS DISTINCT FROM 'sent_to_others')
"""

_TRIP_ITEMS = """
    SELECT i.id, i.user_id, i.trip_id, i.invoice_id, i.role, i.txn_id AS line_id
    FROM trip_items i
    WHERE NOT i.excluded
      AND NOT EXISTS (
          SELECT 1 FROM transactions t
          WHERE t.id = i.txn_id AND t.user_id = i.user_id AND t.txn_type = 'sent_to_others'
      )
      AND NOT EXISTS (
          SELECT 1 FROM invoices v
          JOIN documents d ON d.id = v.document_id AND d.user_id = v.user_id
          WHERE v.id = i.invoice_id AND v.user_id = i.user_id
            AND d.triage ->> 'money_moved' = 'transfer'
      )
"""

# As 0044 left it.
_MERCHANTS_0044 = "SELECT m.id, m.name, m.country, m.platform FROM merchants m"
_MERCHANTS = """
    SELECT m.id, m.name, m.country, m.platform
    FROM merchants m
    WHERE NOT EXISTS (
              SELECT 1 FROM invoices v
              JOIN documents d ON d.id = v.document_id AND d.user_id = v.user_id
              WHERE v.merchant_id = m.id AND d.triage ->> 'money_moved' = 'transfer'
          )
       OR EXISTS (SELECT 1 FROM admin_spending_invoices ai WHERE ai.merchant_id = m.id)
       OR EXISTS (SELECT 1 FROM admin_spending_contracts c WHERE c.merchant_id = m.id)
"""


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"migration_{name}", _HERE / f"{name}.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"migration {name} not found")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _view(name: str, query: str) -> None:
    op.execute(f"CREATE OR REPLACE VIEW {name} AS {query}")


def replace_admin_ledger() -> None:
    """Rebuild `admin_spending_ledger` from `spend_ledger` as it is now, less transfers."""
    ledger = _load("0065_admin_spending_ledger")._admin_ledger()
    _view("admin_spending_ledger", ledger + _LEDGER_FILTER)


def upgrade() -> None:
    _view("admin_spending_invoices", _load("0061_paid_with_and_nudge")._INVOICES + _NOT_A_TRANSFER)
    replace_admin_ledger()
    _view("admin_spending_trip_items", _TRIP_ITEMS)
    _view("admin_spending_merchants", _MERCHANTS)


def downgrade() -> None:
    before = _load("0065_admin_spending_ledger")
    _view("admin_spending_merchants", _MERCHANTS_0044)
    _view("admin_spending_trip_items", before._TRIP_ITEMS)
    _view("admin_spending_ledger", before._admin_ledger())
    _view("admin_spending_invoices", _load("0061_paid_with_and_nudge")._INVOICES)

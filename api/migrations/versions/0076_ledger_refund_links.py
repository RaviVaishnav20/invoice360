"""The spend ledger counts a linked refund once (REVIEW.md H7).

Matching now links a refund document (stored negative) to the card or bank credit that brought the
money back (`app.matching.engine`). Before, both took the amount off spend. A credit's
`statement` line now leaves out what such links allocate of it, as a charge's line leaves out what
paying links allocate: the refund counts once, through the document.

A refunding link is one that pays (`auto` or `user`) between a counted invoice with a negative
total and a transaction that counts as a refund (`spend_status` `refund`, a credit). Nothing else
in the ledger changes: the invoice line, FX fees, cash and transfer costs are as 0062 left them.

`spend_ledger` is replaced with the same columns, and `admin_spending_ledger` is rebuilt from its
new definition, as 0065 requires of a migration that replaces `spend_ledger`.

The ledger's text is 0062's (a merged migration is never edited), with its `allocated` part
replaced.

Revision ID: 0076
Revises: 0075
Create Date: 2026-12-24
"""

import importlib.util
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

from alembic import op

revision: str = "0076"
down_revision: str | None = "0075"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_HERE = Path(__file__).resolve().parent


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"migration_{name}", _HERE / f"{name}.py")
    if spec is None or spec.loader is None:
        raise RuntimeError(f"migration {name} not found")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_ALLOCATED_0062 = """
allocated AS (
    SELECT user_id, txn_id, sum(allocated_amount) AS allocated
    FROM paying
    GROUP BY user_id, txn_id
),"""

_ALLOCATED = """
refunding AS (
    SELECT pl.user_id, pl.txn_id, pl.allocated_amount
    FROM payment_links pl
    JOIN counted c ON c.id = pl.invoice_id AND c.user_id = pl.user_id
    JOIN transactions t ON t.id = pl.txn_id AND t.user_id = pl.user_id
    WHERE pl.status IN ('auto', 'user')
      AND t.spend_status = 'refund'
      AND t.direction = 'credit'
      AND t.amount <> 0
      AND c.grand_total < 0
),
allocated AS (
    SELECT user_id, txn_id, sum(allocated_amount) AS allocated
    FROM (
        SELECT user_id, txn_id, allocated_amount FROM paying
        UNION ALL
        SELECT user_id, txn_id, allocated_amount FROM refunding
    ) links
    GROUP BY user_id, txn_id
),"""


def _ledger_0062() -> str:
    text: str = _load("0062_spend_ledger")._LEDGER
    if text.count(_ALLOCATED_0062) != 1:
        raise RuntimeError("0062's ledger text is not as expected")
    return text


def _replace(ledger: str) -> None:
    op.execute(f"CREATE OR REPLACE VIEW spend_ledger WITH (security_invoker = true) AS {ledger}")
    admin = _load("0065_admin_spending_ledger")
    op.execute(f"CREATE OR REPLACE VIEW admin_spending_ledger AS {admin._admin_ledger()}")


def upgrade() -> None:
    _replace(_ledger_0062().replace(_ALLOCATED_0062, _ALLOCATED))


def downgrade() -> None:
    _replace(_ledger_0062())

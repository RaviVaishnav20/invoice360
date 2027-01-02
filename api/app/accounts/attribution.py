"""Who paid each line of spend (S-29.2, §12), for "Paid from", the Accounts tab and the
Overview's account filter (S-34.4).

`attributed` gives every spend-ledger line (`app.ledger`) to an account, so "Paid from" adds up
to the Overview's total spend and an account's spend is its slice of it:

- `statement`, `cash` and `transfer_cost` lines: the account of the transaction they come from.
- `invoice` lines, with their `fx_fee` line: the accounts of the invoice's paying links (`auto` and
  `user`), each getting what its transaction was charged for the invoice (in AED, as the ledger
  works it out). What the links don't cover goes to the account the user said paid it ("Paid
  with", `invoices.paid_account_id`, S-34.9), else to "Cash" for an invoice paid in cash, else to
  "Not linked to an account". A remainder under a fil goes to the link that paid most.
- A transaction with no account (a statement whose account was never chosen) is "Not linked to
  an account" too.

The user's own data only; never during "view as" (§13).
"""

import datetime as dt
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app import ledger
from app.admin.views import USER_TABLES
from app.models import Invoice, PaymentLink, Transaction
from app.models.payment_link import PAYING
from app.models.statement import Direction, SpendStatus

ZERO = Decimal(0)
HALF_FIL = Decimal("0.005")
CASH = "cash"  # an invoice paid in cash that no transaction paid
UNLINKED = "unlinked"  # an invoice no transaction paid, or a transaction with no account
# In "Paid from" (S-35.8): an unlinked invoice dated after the newest statement, so no statement
# could have shown what paid it yet.
AWAITING = "awaiting"

Key = uuid.UUID | str  # an account, CASH, UNLINKED or (in "Paid from") AWAITING
# The ledger line a share comes from: ("invoice", invoice id) for an invoice and its fee line,
# else (kind, line id).
LineKey = tuple[str, uuid.UUID]


@dataclass(frozen=True)
class Share:
    key: Key
    day: dt.date
    aed: Decimal
    kind: str  # the ledger line's kind
    line: LineKey | None = None
    # The transaction a statement, cash or transfer-cost line comes from; None for an invoice.
    txn_id: uuid.UUID | None = None


def attributed(
    db: Session,
    user_id: uuid.UUID,
    start: dt.date,
    end: dt.date,
    countries: Sequence[str] = (),
) -> list[Share]:
    """Every ledger line between `start` and `end` (spend days), given to who paid it."""
    base = ledger.lines(USER_TABLES, user_id, [c.upper() for c in countries])
    rows = db.execute(
        select(
            base.c.kind,
            base.c.line_id,
            base.c.invoice_id,
            base.c.txn_id,
            base.c.day,
            base.c.aed,
            base.c.currency,
            base.c.grand_total,
        ).where(base.c.day >= start, base.c.day <= end)
    ).all()

    txn_ids = {r.txn_id for r in rows if r.txn_id is not None}
    accounts: dict[uuid.UUID, uuid.UUID | None] = {}
    if txn_ids:
        accounts = dict(
            db.execute(
                select(Transaction.id, Transaction.account_id).where(
                    Transaction.user_id == user_id, Transaction.id.in_(txn_ids)
                )
            ).all()
        )

    # An invoice's own line and its fee line, which share its spend day.
    invoices: dict[uuid.UUID, dict[str, Any]] = {}
    out: list[Share] = []
    for r in rows:
        if r.kind == ledger.Kind.INVOICE.value:
            inv = invoices.setdefault(r.invoice_id, {"fee": ZERO})
            inv.update(day=r.day, aed=r.aed, currency=r.currency, total=r.grand_total)
        elif r.kind == ledger.Kind.FX_FEE.value:
            invoices.setdefault(r.invoice_id, {"fee": ZERO})["fee"] += r.aed
        else:
            account = accounts.get(r.txn_id) if r.txn_id else None
            out.append(
                Share(account or UNLINKED, r.day, r.aed, r.kind, (r.kind, r.line_id), r.txn_id)
            )
    out.extend(_invoice_shares(db, user_id, invoices))
    return out


def _invoice_shares(
    db: Session, user_id: uuid.UUID, invoices: dict[uuid.UUID, dict[str, Any]]
) -> list[Share]:
    ids = [i for i, inv in invoices.items() if "aed" in inv]
    if not ids:
        return []
    methods: dict[uuid.UUID, str | None] = {}
    paid_with: dict[uuid.UUID, uuid.UUID] = {}
    for invoice_id, method, account_id in db.execute(
        select(Invoice.id, Invoice.payment_method, Invoice.paid_account_id).where(
            Invoice.user_id == user_id, Invoice.id.in_(ids)
        )
    ):
        methods[invoice_id] = method
        if account_id is not None:
            paid_with[invoice_id] = account_id
    links: dict[uuid.UUID, list[tuple[uuid.UUID | None, Decimal, str | None, Decimal, Decimal]]]
    links = defaultdict(list)
    # The links the ledger counts as paying (migration 0062, `paying`), and those linking a refund
    # document to the credit that brought the money back (0076, `refunding`).
    for invoice_id, account_id, allocated, currency, amount, amount_aed in db.execute(
        select(
            PaymentLink.invoice_id,
            Transaction.account_id,
            PaymentLink.allocated_amount,
            Transaction.currency,
            Transaction.amount,
            Transaction.amount_aed,
        )
        .join(
            Transaction,
            and_(Transaction.id == PaymentLink.txn_id, Transaction.user_id == PaymentLink.user_id),
        )
        .where(
            PaymentLink.user_id == user_id,
            PaymentLink.invoice_id.in_(ids),
            PaymentLink.status.in_(PAYING),
            or_(
                and_(
                    Transaction.spend_status == SpendStatus.SPEND.value,
                    Transaction.direction == Direction.DEBIT.value,
                ),
                and_(
                    Transaction.spend_status == SpendStatus.REFUND.value,
                    Transaction.direction == Direction.CREDIT.value,
                ),
            ),
            Transaction.amount != 0,
            Transaction.amount_aed.is_not(None),
        )
        .order_by(PaymentLink.invoice_id, PaymentLink.txn_id)
    ).all():
        if amount_aed is not None:  # filtered above
            links[invoice_id].append((account_id, allocated, currency, amount, amount_aed))

    out: list[Share] = []
    kind = ledger.Kind.INVOICE.value
    for invoice_id in ids:
        inv = invoices[invoice_id]
        day, aed, total = inv["day"], inv["aed"], inv["total"]
        whole = aed + inv["fee"]
        paid: dict[Key, Decimal] = defaultdict(Decimal)
        # A bill is paid by debits; a refund (both negative) goes back through credits.
        if total and aed and (total > 0) == (aed > 0):
            sign = 1 if total > 0 else -1
            for account_id, allocated, currency, amount, amount_aed in links.get(invoice_id, []):
                if currency == inv["currency"]:
                    charged = allocated * abs(aed) / abs(total)
                else:
                    charged = allocated * abs(amount_aed) / abs(amount)
                paid[account_id or UNLINKED] += sign * charged
        rest = whole - sum(paid.values(), ZERO)
        if paid and abs(rest) < HALF_FIL:
            top = max(paid, key=lambda k: (paid[k], str(k)))
            paid[top] += rest
            rest = ZERO
        for key, amount_paid in paid.items():
            out.append(Share(key, day, amount_paid, kind, (kind, invoice_id)))
        if rest != 0:
            out.append(
                Share(
                    _fallback(invoice_id, methods, paid_with), day, rest, kind, (kind, invoice_id)
                )
            )
    return out


def _fallback(
    invoice_id: uuid.UUID,
    methods: dict[uuid.UUID, str | None],
    paid_with: dict[uuid.UUID, uuid.UUID],
) -> Key:
    """Who paid what an invoice's links don't cover: the account the user named, else cash for an
    invoice paid in cash, else "Not linked to an account"."""
    if invoice_id in paid_with:
        return paid_with[invoice_id]
    return CASH if methods.get(invoice_id) == "cash" else UNLINKED

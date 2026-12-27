"""An invoice paid in instalments (S-34.26, architecture §10.1, §10.4). Pure, no database.

An instalment is left out of spend when its purchase is found on a statement of the same card
(`app.statements.special`). When the plan was booked at the shop, or the purchase's statement was
never uploaded, only the invoice shows the purchase: the invoice and each instalment would both
count. So such a plan (the instalments of one account, amount and count) is linked to the invoice
it pays off, each instalment for its own amount, and the invoice counts once.

An invoice fits a plan when it is in the plan's currency, its total is the instalment times the
count within `TOLERANCE`, it isn't after the instalment, and the instalment is due by then (its
number in months, and `BOOKING_DAYS` to book the plan). Another card than the invoice prints
never fits.

- **Linked:** the invoice's merchant is named in full or its card is the plan's, no other invoice
  fits the plan that well, the invoice fits no other plan, and no instalment number repeats (two
  equal plans look the same).
- **Suggested**, on the plan's first instalment only: any other fit. Accepting it links the rest
  of the plan too.
- The user's answers stand: an instalment they linked to an invoice takes its whole plan there,
  and an invoice they refused for one instalment is never offered to that plan again.
"""

import datetime as dt
import uuid
from collections import Counter, defaultdict
from collections.abc import Collection, Sequence, Set
from dataclasses import dataclass
from decimal import Decimal

from app.matching.score import (
    SCORE_PLACES,
    W_AMOUNT,
    W_CARD,
    W_DATE,
    W_MERCHANT,
    InvoiceSide,
    TxnSide,
    merchant_similarity,
    other_card,
    same_card,
)
from app.models.payment_link import LinkStatus

TOLERANCE = Decimal("1.00")  # instalment x count against the total: rounding of each instalment
MONTH_DAYS = 31
BOOKING_DAYS = 62  # from the purchase to the plan's booking

Pair = tuple[uuid.UUID, uuid.UUID]  # (invoice id, transaction id)
PlanKey = tuple[uuid.UUID | None, str | None, Decimal, int]


@dataclass(frozen=True)
class Instalment:
    """A counted instalment row whose purchase isn't on a statement."""

    txn: TxnSide
    no: int
    count: int

    @property
    def key(self) -> PlanKey:
        return self.txn.account_id, self.txn.currency, self.txn.amount, self.count

    @property
    def day(self) -> dt.date:
        day = self.txn.txn_date or self.txn.post_date
        if day is None:
            raise ValueError("an instalment needs a date")
        return day


def fits(invoice: InvoiceSide, row: Instalment) -> bool:
    if invoice.currency != row.txn.currency or other_card(invoice, row.txn):
        return False
    if abs(row.txn.amount * row.count - invoice.total) > TOLERANCE:
        return False
    return 0 <= (row.day - invoice.date).days <= row.no * MONTH_DAYS + BOOKING_DAYS


def _named(invoice: InvoiceSide, row: Instalment) -> bool:
    return merchant_similarity(invoice.names, row.txn.texts) == 1 or same_card(invoice, row.txn)


def _score(invoice: InvoiceSide, row: Instalment) -> Decimal:
    total = W_AMOUNT + W_DATE + W_MERCHANT * merchant_similarity(invoice.names, row.txn.texts)
    if same_card(invoice, row.txn):
        total += W_CARD
    return min(Decimal(1), total).quantize(SCORE_PLACES)


def plan_links(
    invoices: Sequence[InvoiceSide],
    rows: Sequence[Instalment],
    *,
    taken: Set[uuid.UUID] = frozenset(),
    chosen: Collection[Pair] = (),
    rejected: Collection[Pair] = (),
) -> dict[Pair, tuple[str, Decimal]]:
    """The links to store: (invoice id, transaction id) → (status, score). `taken` invoices are
    paid by an ordinary charge; `chosen` and `rejected` are the user's own answers."""
    plans: dict[PlanKey, list[Instalment]] = defaultdict(list)
    for row in sorted(rows, key=lambda r: (r.day, r.no, r.txn.id)):
        plans[row.key].append(row)
    by_id = {i.id: i for i in invoices}
    invoice_of = {txn_id: invoice_id for invoice_id, txn_id in chosen}
    refused: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for invoice_id, txn_id in rejected:
        refused[txn_id].add(invoice_id)

    out: dict[Pair, tuple[str, Decimal]] = {}
    fitting: dict[PlanKey, list[InvoiceSide]] = {}
    claimed: set[uuid.UUID] = set()  # invoices the user linked an instalment to
    for key, plan in plans.items():
        mine = {invoice_of[r.txn.id] for r in plan if r.txn.id in invoice_of}
        if mine:
            claimed |= mine
            target = by_id.get(next(iter(mine))) if len(mine) == 1 else None
            if target is not None:
                _link(out, target, [r for r in plan if r.txn.id not in invoice_of], refused)
            continue
        no = {i for r in plan for i in refused[r.txn.id]}
        fitting[key] = [
            i
            for i in invoices
            if i.id not in taken and i.id not in no and all(fits(i, r) for r in plan)
        ]
    fitting = {k: [i for i in found if i.id not in claimed] for k, found in fitting.items()}
    plans_of = Counter(i.id for found in fitting.values() for i in found)
    for key, found in fitting.items():
        plan = plans[key]
        named = [i for i in found if any(_named(i, r) for r in plan)]
        repeats = len({r.no for r in plan}) < len(plan)
        if len(named) == 1 and plans_of[named[0].id] == 1 and not repeats:
            _link(out, named[0], plan, refused)
            continue
        for invoice in found:
            pair = (invoice.id, plan[0].txn.id)
            out[pair] = (LinkStatus.SUGGESTED.value, _score(invoice, plan[0]))
    return out


def _link(
    out: dict[Pair, tuple[str, Decimal]],
    invoice: InvoiceSide,
    rows: Sequence[Instalment],
    refused: dict[uuid.UUID, set[uuid.UUID]],
) -> None:
    for row in rows:
        if invoice.id not in refused[row.txn.id] and fits(invoice, row):
            out[(invoice.id, row.txn.id)] = (LinkStatus.AUTO.value, _score(invoice, row))

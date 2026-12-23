"""Links the user makes, accepts, changes and takes away (S-28.2, architecture §10.4).

One charge can pay several invoices (a split shipment) and one invoice can be paid by several
charges (a gift card and a card): each link carries its `allocated_amount`, in the transaction's
currency. The links that pay (`PAYING`: the engine's `auto` ones and the user's own) never add up
to more than the transaction, nor to more than the invoice's total:

- **Transaction:** the allocations, summed, are at most its amount.
- **Invoice:** each allocation is turned into the invoice's currency: as it is when the
  currencies are the same, by the foreign amount the bank printed when that is the invoice's
  currency (both exact), else through the two AED amounts (the card's FX markup makes that
  inexact, so the sum may pass the total by `MATCH_FX_TOLERANCE`). When a rate is missing the
  invoice side can't be checked, and isn't.

A new link takes what is left on the smaller side unless the user gives an amount: AED 450
linked to a 300 invoice allocates 300, and the 150 left goes to the next invoice.

Linking by hand keeps what the user saw: an `auto` link of the same invoice or transaction
becomes the user's own, so the engine, which leaves the user's invoices and transactions alone,
never drops it. Rejecting a suggestion and unlinking a link both keep the pair as `rejected`, so
the engine never offers it again. After every change the engine runs (`refresh_links`), so
suggestions on a side the user has now linked go away. The caller commits.
"""

import uuid
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.matching.engine import invoice_side, lock, refresh_links, rules, txn_side
from app.matching.score import score
from app.models import Account, Invoice, Merchant, PaymentLink, Transaction
from app.models.invoice import REFUND
from app.models.payment_link import PAYING, LinkStatus
from app.models.statement import Direction

AED = "AED"
CENTS = Decimal("0.01")

INVOICE_NOT_FOUND = "Invoice not found."
TXN_NOT_FOUND = "Transaction not found."
LINK_NOT_FOUND = "Link not found."
NOT_PAYABLE_INVOICE = "Only an invoice with a total that counts can be linked to a payment."
NOT_PAYABLE_TXN = "Only a payment out can be linked to an invoice."
ALREADY_LINKED = "These two are already linked."
TXN_FULL = "This transaction is already fully linked. Unlink one of its invoices first."
INVOICE_FULL = "This invoice is already fully paid. Unlink one of its payments first."
OVER_TXN = "The links would add up to more than the transaction ({amount})."
OVER_INVOICE = "The links would add up to more than the invoice ({amount})."


class NotFound(Exception):
    pass


class LinkError(Exception):
    """A change the totals or the two sides don't allow. The message is shown to the user."""


@dataclass(frozen=True)
class InvoicePaid:
    """How much of an invoice its paying links cover, in the invoice's currency. `paid` is None
    when one of them can't be turned into it (a rate is missing)."""

    paid: Decimal | None
    exact: bool

    def remaining(self, total: Decimal) -> Decimal | None:
        return None if self.paid is None else total - self.paid


def money(value: Decimal) -> Decimal:
    return value.quantize(CENTS, rounding=ROUND_HALF_UP)


def _txn_aed_rate(txn: Transaction) -> Decimal | None:
    if txn.currency == AED:
        return Decimal(1)
    if txn.amount_aed is not None and txn.amount:
        return txn.amount_aed / txn.amount
    return None


def _invoice_aed_rate(invoice: Invoice) -> Decimal | None:
    if invoice.currency == AED:
        return Decimal(1)
    if invoice.grand_total_aed is not None and invoice.grand_total:
        return invoice.grand_total_aed / invoice.grand_total
    return None


def to_invoice_currency(
    amount: Decimal, txn: Transaction, invoice: Invoice
) -> tuple[Decimal | None, bool]:
    """`amount` of the transaction in the invoice's currency, and whether that is exact."""
    if txn.currency is not None and txn.currency == invoice.currency:
        return amount, True
    if txn.foreign_currency == invoice.currency and txn.foreign_amount and txn.amount:
        return amount * txn.foreign_amount / txn.amount, True
    txn_rate, invoice_rate = _txn_aed_rate(txn), _invoice_aed_rate(invoice)
    if txn_rate is None or not invoice_rate:
        return None, False
    return amount * txn_rate / invoice_rate, False


def to_txn_currency(amount: Decimal, txn: Transaction, invoice: Invoice) -> Decimal | None:
    """`amount` of the invoice in the transaction's currency, to the cent."""
    if txn.currency is not None and txn.currency == invoice.currency:
        return amount
    if txn.foreign_currency == invoice.currency and txn.foreign_amount and txn.amount:
        return money(amount * txn.amount / txn.foreign_amount)
    txn_rate, invoice_rate = _txn_aed_rate(txn), _invoice_aed_rate(invoice)
    if not txn_rate or invoice_rate is None:
        return None
    return money(amount * invoice_rate / txn_rate)


def paid_of(db: Session, invoices: list[Invoice]) -> dict[uuid.UUID, InvoicePaid]:
    """What the paying links cover of each invoice."""
    by_id = {i.id: i for i in invoices}
    sums: dict[uuid.UUID, Decimal | None] = dict.fromkeys(by_id, Decimal(0))
    exact: dict[uuid.UUID, bool] = dict.fromkeys(by_id, True)
    if by_id:
        rows = db.execute(
            select(PaymentLink.invoice_id, PaymentLink.allocated_amount, Transaction)
            .join(
                Transaction,
                and_(
                    Transaction.id == PaymentLink.txn_id,
                    Transaction.user_id == PaymentLink.user_id,
                ),
            )
            .where(PaymentLink.invoice_id.in_(by_id), PaymentLink.status.in_(PAYING))
        ).all()
        for invoice_id, allocated, txn in rows:
            converted, is_exact = to_invoice_currency(allocated, txn, by_id[invoice_id])
            current = sums[invoice_id]
            sums[invoice_id] = None if current is None or converted is None else current + converted
            exact[invoice_id] = exact[invoice_id] and is_exact
    return {i: InvoicePaid(None if s is None else money(s), exact[i]) for i, s in sums.items()}


def allocated_of(db: Session, txn_ids: list[uuid.UUID]) -> dict[uuid.UUID, Decimal]:
    """The sum of each transaction's paying allocations."""
    out = dict.fromkeys(txn_ids, Decimal(0))
    if txn_ids:
        for txn_id, allocated in db.execute(
            select(PaymentLink.txn_id, PaymentLink.allocated_amount).where(
                PaymentLink.txn_id.in_(txn_ids), PaymentLink.status.in_(PAYING)
            )
        ):
            out[txn_id] += allocated
    return out


def slack(invoice: Invoice, paid: InvoicePaid) -> Decimal:
    """How far past its total an invoice's links may go: nothing when every allocation is in its
    currency, the FX tolerance otherwise."""
    if paid.exact or invoice.grand_total is None:
        return Decimal(0)
    return invoice.grand_total * get_settings().match_fx_tolerance


def _label(amount: Decimal | None, currency: str | None) -> str:
    value = f"{amount:,.2f}" if amount is not None else "-"
    return f"{currency} {value}" if currency else value


def check_totals(db: Session, invoice: Invoice, txn: Transaction) -> None:
    """Raise `LinkError` when the paying links of either side add up to more than it."""
    if allocated_of(db, [txn.id])[txn.id] > txn.amount:
        raise LinkError(OVER_TXN.format(amount=_label(txn.amount, txn.currency)))
    paid = paid_of(db, [invoice])[invoice.id]
    total = invoice.grand_total
    if paid.paid is not None and total is not None and paid.paid > total + slack(invoice, paid):
        raise LinkError(OVER_INVOICE.format(amount=_label(total, invoice.currency)))


def default_amount(db: Session, invoice: Invoice, txn: Transaction) -> Decimal:
    """What a new link allocates: what is left on the smaller side, in the transaction's
    currency."""
    left_txn = txn.amount - allocated_of(db, [txn.id])[txn.id]
    if left_txn <= 0:
        raise LinkError(TXN_FULL)
    paid = paid_of(db, [invoice])[invoice.id]
    left_invoice = paid.remaining(invoice.grand_total or Decimal(0))
    if left_invoice is None:
        return left_txn
    if left_invoice <= slack(invoice, paid):
        raise LinkError(INVOICE_FULL)
    in_txn = to_txn_currency(left_invoice, txn, invoice)
    if in_txn is None:
        return left_txn
    exact = to_invoice_currency(Decimal(1), txn, invoice)[1]
    if not exact and left_txn <= in_txn * (1 + get_settings().match_fx_tolerance):
        return left_txn  # the card's FX markup: the whole charge paid it
    return min(left_txn, in_txn)


def _invoice(db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID) -> Invoice:
    invoice = db.scalar(select(Invoice).where(Invoice.id == invoice_id, Invoice.user_id == user_id))
    if invoice is None:
        raise NotFound(INVOICE_NOT_FOUND)
    return invoice


def _txn(db: Session, user_id: uuid.UUID, txn_id: uuid.UUID) -> Transaction:
    txn = db.scalar(
        select(Transaction).where(Transaction.id == txn_id, Transaction.user_id == user_id)
    )
    if txn is None:
        raise NotFound(TXN_NOT_FOUND)
    return txn


def _link(db: Session, user_id: uuid.UUID, link_id: uuid.UUID) -> PaymentLink:
    link = db.scalar(
        select(PaymentLink).where(PaymentLink.id == link_id, PaymentLink.user_id == user_id)
    )
    if link is None:
        raise NotFound(LINK_NOT_FOUND)
    return link


def payable_invoice(invoice: Invoice) -> bool:
    return (
        invoice.counts_in_totals
        and invoice.currency is not None
        and invoice.grand_total is not None
        and invoice.grand_total > 0
        and invoice.doc_kind != REFUND
    )


def payable_txn(txn: Transaction) -> bool:
    return txn.direction == Direction.DEBIT.value and txn.amount > 0 and txn.duplicate_of_id is None


def _adopt(db: Session, invoice_id: uuid.UUID, txn_id: uuid.UUID) -> None:
    """The engine's links of either side become the user's own, so they stay."""
    for other in db.scalars(
        select(PaymentLink).where(
            PaymentLink.status == LinkStatus.AUTO.value,
            or_(PaymentLink.invoice_id == invoice_id, PaymentLink.txn_id == txn_id),
        )
    ):
        other.status = LinkStatus.USER.value


def _score(db: Session, invoice: Invoice, txn: Transaction) -> Decimal:
    merchant = db.get(Merchant, invoice.merchant_id) if invoice.merchant_id else None
    last4 = db.scalar(
        select(Account.last4).where(Account.id == txn.account_id, Account.user_id == txn.user_id)
    )
    side = invoice_side(invoice, merchant)
    value = score(side, txn_side(txn, last4), rules()) if side else None
    return value if value is not None else Decimal(0)


def link(
    db: Session,
    user_id: uuid.UUID,
    invoice_id: uuid.UUID,
    txn_id: uuid.UUID,
    amount: Decimal | None = None,
) -> PaymentLink:
    """Link an invoice and a transaction by hand, or accept the engine's suggestion of them."""
    lock(db, user_id)
    invoice = _invoice(db, user_id, invoice_id)
    txn = _txn(db, user_id, txn_id)
    if not payable_invoice(invoice):
        raise LinkError(NOT_PAYABLE_INVOICE)
    if not payable_txn(txn):
        raise LinkError(NOT_PAYABLE_TXN)
    existing = db.scalar(
        select(PaymentLink).where(
            PaymentLink.invoice_id == invoice.id, PaymentLink.txn_id == txn.id
        )
    )
    if existing is not None and existing.status in PAYING:
        raise LinkError(ALREADY_LINKED)
    _adopt(db, invoice.id, txn.id)
    db.flush()
    value = amount if amount is not None else default_amount(db, invoice, txn)
    if existing is None:
        existing = PaymentLink(
            user_id=user_id,
            invoice_id=invoice.id,
            txn_id=txn.id,
            score=_score(db, invoice, txn),
            allocated_amount=value,
            status=LinkStatus.USER.value,
        )
        db.add(existing)
    else:
        existing.status = LinkStatus.USER.value
        existing.allocated_amount = value
    db.flush()
    check_totals(db, invoice, txn)
    refresh_links(db, user_id)
    return existing


def set_amount(db: Session, user_id: uuid.UUID, link_id: uuid.UUID, amount: Decimal) -> PaymentLink:
    """Change how much of the transaction a link allocates. The link becomes the user's own."""
    lock(db, user_id)
    found = _link(db, user_id, link_id)
    if found.status not in PAYING:
        raise NotFound(LINK_NOT_FOUND)
    _adopt(db, found.invoice_id, found.txn_id)
    found.status = LinkStatus.USER.value
    found.allocated_amount = amount
    db.flush()
    check_totals(db, _invoice(db, user_id, found.invoice_id), _txn(db, user_id, found.txn_id))
    refresh_links(db, user_id)
    return found


def unlink(db: Session, user_id: uuid.UUID, link_id: uuid.UUID) -> None:
    """Reject a suggestion or take a link away. The pair is kept as `rejected`, so the engine
    never offers it again; linking it by hand later still works."""
    lock(db, user_id)
    found = _link(db, user_id, link_id)
    if found.status == LinkStatus.REJECTED.value:
        return
    found.status = LinkStatus.REJECTED.value
    db.flush()
    refresh_links(db, user_id)

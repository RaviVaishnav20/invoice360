"""What the invoice and transaction screens show of payment links (S-28.2, architecture §10.4).

- `invoice_payments`: the invoice, the transactions paying it and the engine's suggestions.
- `txn_payments`: the transaction, the invoices it pays and the engine's suggestions.
- `invoice_candidates` / `txn_candidates`: the "Link manually" search. Without a search text, the
  other side's items dated near this one (a payment comes after its invoice, so the window leans
  that way); with one, any date, matched on the merchant, the description, the invoice or order
  number, or the amount. Items already fully linked are left out; the best scored come first.

Read in the user's row-level-security scope. Transactions are never shown to the admin (§13), so
none of this is open during "view as". Descriptions and merchant names are document content:
never log them.
"""

import datetime as dt
import uuid
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session

from app.matching.engine import invoice_side, rules, txn_side
from app.matching.manual import (
    INVOICE_NOT_FOUND,
    TXN_NOT_FOUND,
    NotFound,
    allocated_of,
    paid_of,
    payable_invoice,
    payable_txn,
)
from app.matching.paid_with import account_name
from app.matching.score import score
from app.models import Account, Invoice, Merchant, PaymentLink, Transaction
from app.models.invoice import REFUND
from app.models.payment_link import PAYING, LinkStatus
from app.models.statement import Direction

CANDIDATES = 20
SCANNED = 200  # rows read before scoring and keeping the best CANDIDATES
# Without a search text: invoices from this many days before a payment to this many after, and
# the reverse for payments.
BEFORE_DAYS = 45
AFTER_DAYS = 7


class InvoiceBrief(BaseModel):
    id: uuid.UUID
    merchant: str | None
    date: dt.date | None
    invoice_no: str | None
    total: Decimal | None
    currency: str | None
    total_aed: Decimal | None
    # What the paying links leave unpaid, in the invoice's currency; null when a rate is missing.
    remaining: Decimal | None


class TxnBrief(BaseModel):
    id: uuid.UUID
    statement_id: uuid.UUID
    date: dt.date | None
    description: str | None
    account: str | None  # "Nickname ••4821", else "Emirates NBD credit card ••4821"
    amount: Decimal
    currency: str | None
    amount_aed: Decimal | None
    remaining: Decimal  # what the paying links leave unallocated, in its currency


class LinkOut(BaseModel):
    id: uuid.UUID
    status: str  # auto, user or suggested
    score: Decimal
    allocated_amount: Decimal  # in the transaction's currency
    currency: str | None
    invoice: InvoiceBrief
    txn: TxnBrief


class InvoicePayments(BaseModel):
    invoice: InvoiceBrief
    payable: bool  # whether it can be linked at all
    refund: bool  # a refund document: its links are the credits that brought the money back
    links: list[LinkOut]
    suggestions: list[LinkOut]


class TxnPayments(BaseModel):
    txn: TxnBrief
    payable: bool
    refund: bool  # a credit: its links are refund documents
    links: list[LinkOut]
    suggestions: list[LinkOut]


class InvoiceCandidate(BaseModel):
    invoice: InvoiceBrief
    score: Decimal | None


class TxnCandidate(BaseModel):
    txn: TxnBrief
    score: Decimal | None


def _invoice_briefs(db: Session, invoices: list[Invoice]) -> dict[uuid.UUID, InvoiceBrief]:
    paid = paid_of(db, invoices)
    names: dict[uuid.UUID, str] = {
        merchant_id: name
        for merchant_id, name in db.execute(
            select(Merchant.id, Merchant.name).where(
                Merchant.id.in_({i.merchant_id for i in invoices if i.merchant_id})
            )
        )
    }
    return {
        i.id: InvoiceBrief(
            id=i.id,
            merchant=names.get(i.merchant_id) if i.merchant_id else None,
            date=i.date,
            invoice_no=i.invoice_no,
            total=i.grand_total,
            currency=i.currency,
            total_aed=i.grand_total_aed,
            # A refund (stored negative) is linked at its size (REVIEW.md H7).
            remaining=paid[i.id].remaining(abs(i.grand_total or Decimal(0))),
        )
        for i in invoices
    }


def _accounts(db: Session, txns: list[Transaction]) -> dict[uuid.UUID, Account]:
    ids = {t.account_id for t in txns if t.account_id}
    return {a.id: a for a in db.scalars(select(Account).where(Account.id.in_(ids)))}


def _txn_briefs(db: Session, txns: list[Transaction]) -> dict[uuid.UUID, TxnBrief]:
    allocated = allocated_of(db, [t.id for t in txns])
    accounts = _accounts(db, txns)
    return {
        t.id: TxnBrief(
            id=t.id,
            statement_id=t.statement_id,
            date=t.txn_date or t.post_date,
            description=t.merchant or t.description_raw,
            account=account_name(accounts.get(t.account_id)) if t.account_id else None,
            amount=t.amount,
            currency=t.currency,
            amount_aed=t.amount_aed,
            remaining=t.amount - allocated[t.id],
        )
        for t in txns
    }


def _links_out(db: Session, links: list[PaymentLink]) -> list[LinkOut]:
    invoices = db.scalars(
        select(Invoice).where(Invoice.id.in_({k.invoice_id for k in links}))
    ).all()
    txns = db.scalars(
        select(Transaction).where(Transaction.id.in_({k.txn_id for k in links}))
    ).all()
    invoice_briefs = _invoice_briefs(db, list(invoices))
    txn_briefs = _txn_briefs(db, list(txns))
    return [
        LinkOut(
            id=k.id,
            status=k.status,
            score=k.score,
            allocated_amount=k.allocated_amount,
            currency=txn_briefs[k.txn_id].currency,
            invoice=invoice_briefs[k.invoice_id],
            txn=txn_briefs[k.txn_id],
        )
        for k in links
    ]


def links_by_id(db: Session, user_id: uuid.UUID, link_ids: list[uuid.UUID]) -> list[LinkOut]:
    return _links_out(
        db,
        list(
            db.scalars(
                select(PaymentLink).where(
                    PaymentLink.id.in_(link_ids), PaymentLink.user_id == user_id
                )
            )
        ),
    )


def payment_states(db: Session, txn_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """For a statement's rows: `linked` when a link pays from it, else `suggested` when the
    engine suggests an invoice for it."""
    out: dict[uuid.UUID, str] = {}
    if txn_ids:
        for txn_id, status in db.execute(
            select(PaymentLink.txn_id, PaymentLink.status).where(
                PaymentLink.txn_id.in_(txn_ids),
                PaymentLink.status.in_((*PAYING, LinkStatus.SUGGESTED.value)),
            )
        ):
            if status in PAYING:
                out[txn_id] = "linked"
            else:
                out.setdefault(txn_id, "suggested")
    return out


def _split(db: Session, links: list[PaymentLink]) -> tuple[list[LinkOut], list[LinkOut]]:
    out = _links_out(db, [k for k in links if k.status != LinkStatus.REJECTED.value])
    paying = [k for k in out if k.status in PAYING]
    suggested = sorted(
        (k for k in out if k.status == LinkStatus.SUGGESTED.value), key=lambda k: -k.score
    )
    return paying, suggested


def invoice_payments(db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID) -> InvoicePayments:
    invoice = db.scalar(select(Invoice).where(Invoice.id == invoice_id, Invoice.user_id == user_id))
    if invoice is None:
        raise NotFound(INVOICE_NOT_FOUND)
    links = db.scalars(
        select(PaymentLink)
        .where(PaymentLink.invoice_id == invoice.id)
        .order_by(PaymentLink.created_at, PaymentLink.id)
    ).all()
    paying, suggested = _split(db, list(links))
    return InvoicePayments(
        invoice=_invoice_briefs(db, [invoice])[invoice.id],
        payable=payable_invoice(invoice),
        refund=invoice.doc_kind == REFUND,
        links=paying,
        suggestions=suggested,
    )


def txn_payments(db: Session, user_id: uuid.UUID, txn_id: uuid.UUID) -> TxnPayments:
    txn = db.scalar(
        select(Transaction).where(Transaction.id == txn_id, Transaction.user_id == user_id)
    )
    if txn is None:
        raise NotFound(TXN_NOT_FOUND)
    links = db.scalars(
        select(PaymentLink)
        .where(PaymentLink.txn_id == txn.id)
        .order_by(PaymentLink.created_at, PaymentLink.id)
    ).all()
    paying, suggested = _split(db, list(links))
    return TxnPayments(
        txn=_txn_briefs(db, [txn])[txn.id],
        payable=payable_txn(txn),
        refund=txn.direction == Direction.CREDIT.value,
        links=paying,
        suggestions=suggested,
    )


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _amount(text: str) -> Decimal | None:
    try:
        value = Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None
    return value if value.is_finite() and value > 0 else None


def _linked_with(
    db: Session, *, invoice_id: uuid.UUID | None = None, txn_id: uuid.UUID | None = None
) -> set[uuid.UUID]:
    """The other sides this invoice or transaction already pays or is paid by."""
    if invoice_id is not None:
        query = select(PaymentLink.txn_id).where(PaymentLink.invoice_id == invoice_id)
    else:
        query = select(PaymentLink.invoice_id).where(PaymentLink.txn_id == txn_id)
    return set(db.scalars(query.where(PaymentLink.status.in_(PAYING))))


def txn_candidates(
    db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID, text: str | None
) -> list[TxnCandidate]:
    """Transactions that could have paid the invoice."""
    invoice = db.scalar(select(Invoice).where(Invoice.id == invoice_id, Invoice.user_id == user_id))
    if invoice is None:
        raise NotFound(INVOICE_NOT_FOUND)
    day = func.coalesce(Transaction.txn_date, Transaction.post_date)
    query = (
        select(Transaction)
        .where(
            Transaction.user_id == user_id,
            Transaction.direction == Direction.DEBIT.value,
            Transaction.amount > 0,
            Transaction.duplicate_of_id.is_(None),
        )
        .order_by(day.desc(), Transaction.id)
        .limit(SCANNED)
    )
    taken = _linked_with(db, invoice_id=invoice.id)
    if taken:
        query = query.where(Transaction.id.not_in(taken))
    if text:
        amount = _amount(text)
        matches: list[ColumnElement[bool]] = [
            Transaction.description_raw.ilike(_like(text), escape="\\"),
            Transaction.merchant.ilike(_like(text), escape="\\"),
        ]
        if amount is not None:
            matches += [Transaction.amount == amount, Transaction.foreign_amount == amount]
        query = query.where(or_(*matches))
    elif invoice.date is not None:
        query = query.where(
            day.between(
                invoice.date - dt.timedelta(days=AFTER_DAYS),
                invoice.date + dt.timedelta(days=BEFORE_DAYS),
            )
        )
    txns = [t for t in db.scalars(query) if payable_txn(t)]
    briefs = _txn_briefs(db, txns)
    accounts = _accounts(db, txns)
    merchant = db.get(Merchant, invoice.merchant_id) if invoice.merchant_id else None
    side = invoice_side(invoice, merchant)
    out = []
    for txn in txns:
        if briefs[txn.id].remaining <= 0:
            continue
        account = accounts.get(txn.account_id) if txn.account_id else None
        value = (
            score(side, txn_side(txn, account.last4 if account else None), rules())
            if side
            else None
        )
        out.append(TxnCandidate(txn=briefs[txn.id], score=value))
    out.sort(key=lambda c: (-(c.score or 0), _distance(invoice.date, c.txn.date)))
    return out[:CANDIDATES]


def invoice_candidates(
    db: Session, user_id: uuid.UUID, txn_id: uuid.UUID, text: str | None
) -> list[InvoiceCandidate]:
    """Invoices the transaction could have paid."""
    txn = db.scalar(
        select(Transaction).where(Transaction.id == txn_id, Transaction.user_id == user_id)
    )
    if txn is None:
        raise NotFound(TXN_NOT_FOUND)
    query = (
        select(Invoice)
        .outerjoin(Merchant, Merchant.id == Invoice.merchant_id)
        .where(
            Invoice.user_id == user_id,
            Invoice.counts_in_totals.is_(True),
            Invoice.currency.is_not(None),
            Invoice.grand_total > 0,
            or_(Invoice.doc_kind.is_(None), Invoice.doc_kind != REFUND),
        )
        .order_by(Invoice.date.desc().nulls_last(), Invoice.id)
        .limit(SCANNED)
    )
    taken = _linked_with(db, txn_id=txn.id)
    if taken:
        query = query.where(Invoice.id.not_in(taken))
    day = txn.txn_date or txn.post_date
    if text:
        amount = _amount(text)
        matches: list[ColumnElement[bool]] = [
            Merchant.name.ilike(_like(text), escape="\\"),
            Invoice.invoice_no.ilike(_like(text), escape="\\"),
            Invoice.order_no.ilike(_like(text), escape="\\"),
        ]
        if amount is not None:
            matches.append(Invoice.grand_total == amount)
        query = query.where(or_(*matches))
    elif day is not None:
        query = query.where(
            and_(
                Invoice.date >= day - dt.timedelta(days=BEFORE_DAYS),
                Invoice.date <= day + dt.timedelta(days=AFTER_DAYS),
            )
        )
    invoices = list(db.scalars(query))
    briefs = _invoice_briefs(db, invoices)
    merchants = {
        m.id: m
        for m in db.scalars(
            select(Merchant).where(
                Merchant.id.in_({i.merchant_id for i in invoices if i.merchant_id})
            )
        )
    }
    last4 = (
        db.scalar(
            select(Account.last4).where(Account.id == txn.account_id, Account.user_id == user_id)
        )
        if txn.account_id
        else None
    )
    side = txn_side(txn, last4)
    out = []
    for invoice in invoices:
        remaining = briefs[invoice.id].remaining
        if remaining is not None and remaining <= 0:
            continue
        found = invoice_side(
            invoice, merchants.get(invoice.merchant_id) if invoice.merchant_id else None
        )
        value = score(found, side, rules()) if found else None
        out.append(InvoiceCandidate(invoice=briefs[invoice.id], score=value))
    out.sort(key=lambda c: (-(c.score or 0), _distance(day, c.invoice.date)))
    return out[:CANDIDATES]


def _distance(a: dt.date | None, b: dt.date | None) -> int:
    return abs((a - b).days) if a and b else 10_000

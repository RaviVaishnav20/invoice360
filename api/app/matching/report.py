"""How well invoices of a month matched their card charges (S-28.1): `make match-report`.

For one user and one calendar month (by default the month of the user's latest statement), the
card-paid invoices (`payment_method = card`) are each:

- **linked**: the engine linked a transaction automatically;
- **suggested**: only suggestions, the user would confirm one;
- **missed**: nothing.

A link is **wrong** when the transaction's `reference` names another invoice's number. Only demo
charges carry one (`app.demo_statements`), so on real data no link is ever judged wrong; the
engine never reads it.
"""

import datetime as dt
import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import and_, extract, select
from sqlalchemy.orm import Session

from app.models import Invoice, Merchant, PaymentLink, Statement, Transaction
from app.models.payment_link import LinkStatus

CARD = "card"


@dataclass(frozen=True)
class Line:
    invoice_no: str | None
    date: dt.date | None
    merchant: str | None
    total: Decimal | None
    currency: str | None
    outcome: str  # linked, suggested, missed, wrong


@dataclass
class Report:
    month: dt.date | None = None
    card_paid: int = 0
    linked: int = 0
    suggested: int = 0
    missed: int = 0
    wrong: int = 0
    lines: list[Line] = field(default_factory=list)

    @property
    def rate(self) -> Decimal:
        if not self.card_paid:
            return Decimal("0.0")
        return (Decimal(self.linked) / Decimal(self.card_paid) * 100).quantize(Decimal("0.1"))


def latest_month(db: Session, user_id: uuid.UUID) -> dt.date | None:
    end = db.scalar(
        select(Statement.period_end)
        .where(Statement.user_id == user_id, Statement.period_end.is_not(None))
        .order_by(Statement.period_end.desc())
        .limit(1)
    )
    return end.replace(day=1) if end is not None else None


def report(db: Session, user_id: uuid.UUID, month: dt.date | None = None) -> Report:
    month = month or latest_month(db, user_id)
    out = Report(month=month)
    if month is None:
        return out
    invoices = db.execute(
        select(Invoice, Merchant.name)
        .outerjoin(Merchant, Merchant.id == Invoice.merchant_id)
        .where(
            Invoice.user_id == user_id,
            Invoice.payment_method == CARD,
            Invoice.counts_in_totals.is_(True),
            extract("year", Invoice.date) == month.year,
            extract("month", Invoice.date) == month.month,
        )
        .order_by(Invoice.date, Invoice.invoice_no)
    ).all()
    links = db.execute(
        select(PaymentLink.invoice_id, PaymentLink.status, Transaction.reference)
        .join(
            Transaction,
            and_(Transaction.id == PaymentLink.txn_id, Transaction.user_id == PaymentLink.user_id),
        )
        .where(
            PaymentLink.user_id == user_id,
            PaymentLink.status.in_((LinkStatus.AUTO.value, LinkStatus.SUGGESTED.value)),
        )
    ).all()
    by_invoice: dict[uuid.UUID, list[tuple[str, str | None]]] = {}
    for invoice_id, status, reference in links:
        by_invoice.setdefault(invoice_id, []).append((status, reference))
    for invoice, merchant in invoices:
        found = by_invoice.get(invoice.id, [])
        auto = [ref for status, ref in found if status == LinkStatus.AUTO.value]
        if auto:
            ref = auto[0]
            outcome = "wrong" if ref is not None and ref != invoice.invoice_no else "linked"
        elif found:
            outcome = "suggested"
        else:
            outcome = "missed"
        out.card_paid += 1
        setattr(out, outcome, getattr(out, outcome) + 1)
        out.lines.append(
            Line(
                invoice.invoice_no,
                invoice.date,
                merchant,
                invoice.grand_total,
                invoice.currency,
                outcome,
            )
        )
    return out


def render(email: str, result: Report) -> str:
    if result.month is None:
        return f"{email}: no statements."
    head = (
        f"{email}, {result.month:%B %Y}: {result.card_paid} card-paid invoices, "
        f"{result.linked} linked ({result.rate}%), {result.suggested} suggested, "
        f"{result.missed} missed, {result.wrong} wrong."
    )
    rest = [
        f"  {line.outcome:<9} {line.invoice_no or '-':<12} {line.date or '-'}  "
        f"{line.total or '-'} {line.currency or ''}  {line.merchant or '-'}"
        for line in result.lines
        if line.outcome != "linked"
    ]
    return "\n".join([head, *rest])

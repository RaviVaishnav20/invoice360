"""The Loans page's figures, and the user's changes to a loan (S-34.19).

`views` works out, per loan, from its linked rows (`app.loans.detect`): what was paid (as printed,
and in AED as the rows were converted), what is left of the amount (before interest: an EMI pays
interest too, so it is never below zero), the last and next payment, the payments per month for
the chart, and `needs_check`: the payments stopped short of the amount and the user hasn't said
since that it is still running. "Still running" keeps the last day the paying account's statements
cover (`active_confirmed_on`), so the question comes back only when later statements still show
no payment.

The user may change the lender, kind, amount, monthly payment, rate or start (each kept from then
on, `edited`), close or reopen it (the status is theirs from then on), and merge one loan into
another: its rows and its keys move, so detection never splits them again.
"""

import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.fx.convert import FILS
from app.loans.detect import (
    PAYMENT,
    add_months,
    coverage_ends,
    detect_loans,
    stopped,
)
from app.models import ClosedReason, Loan, LoanStatus, Transaction

AED = "AED"
EDITABLE = ("lender", "kind", "amount", "monthly_payment", "rate", "start_date")


class LoanError(Exception):
    """A change the user can't make; the message is shown to them."""


@dataclass(frozen=True)
class MonthPaid:
    month: str  # YYYY-MM
    amount: Decimal
    amount_aed: Decimal | None


@dataclass
class LoanView:
    loan: Loan
    paid: Decimal = Decimal(0)
    paid_aed: Decimal | None = Decimal(0)
    left: Decimal | None = None
    left_aed: Decimal | None = None
    amount_aed: Decimal | None = None
    monthly_payment_aed: Decimal | None = None
    payments: int = 0
    last_payment: dt.date | None = None
    next_payment: dt.date | None = None
    covered_to: dt.date | None = None
    needs_check: bool = False
    months: list[MonthPaid] = field(default_factory=list)


def _aed(amount: Decimal | None, currency: str, rate: Decimal | None) -> Decimal | None:
    if amount is None:
        return None
    if currency == AED:
        return amount
    return (amount * rate).quantize(FILS) if rate is not None else None


def view_of(loan: Loan, rows: Sequence[Transaction], covered: dict[uuid.UUID, dt.date]) -> LoanView:
    view = LoanView(loan)
    payments = sorted(
        (r for r in rows if r.txn_type == PAYMENT and (r.txn_date or r.post_date)),
        key=lambda r: (r.txn_date or r.post_date, r.row_no),
    )
    in_currency = [r for r in payments if (r.currency or loan.currency) == loan.currency]
    view.payments = len(payments)
    view.paid = sum((r.amount for r in in_currency), Decimal(0))
    aeds = [r.amount_aed for r in payments]
    view.paid_aed = (
        sum((a for a in aeds if a is not None), Decimal(0)) if None not in aeds else None
    )
    rate = next((r.fx_rate for r in reversed(rows) if r.fx_rate is not None), None)
    view.amount_aed = _aed(loan.amount, loan.currency, rate)
    view.monthly_payment_aed = _aed(loan.monthly_payment, loan.currency, rate)
    if loan.amount is not None:
        view.left = (
            max(loan.amount - view.paid, Decimal(0))
            if loan.status == LoanStatus.ACTIVE.value
            else None
        )
        view.left_aed = _aed(view.left, loan.currency, rate)
    by_month: dict[str, list[Transaction]] = {}
    for r in payments:
        day = r.txn_date or r.post_date
        if day is not None:  # always: rows without a day are left out above
            by_month.setdefault(day.strftime("%Y-%m"), []).append(r)
    view.months = [
        MonthPaid(
            month,
            sum((r.amount for r in rs), Decimal(0)),
            None
            if any(r.amount_aed is None for r in rs)
            else sum((r.amount_aed or Decimal(0) for r in rs), Decimal(0)),
        )
        for month, rs in sorted(by_month.items())
    ]
    if payments:
        view.last_payment = payments[-1].txn_date or payments[-1].post_date
    ends = [covered[a] for a in {r.account_id for r in payments} if a in covered]
    view.covered_to = max(ends, default=None)
    if loan.status == LoanStatus.ACTIVE.value and view.last_payment is not None:
        view.next_payment = add_months(view.last_payment, 1)
        view.needs_check = (
            "status" not in (loan.edited or ())
            and stopped(view.last_payment, view.covered_to)
            and (
                loan.active_confirmed_on is None
                or (view.covered_to is not None and view.covered_to > loan.active_confirmed_on)
            )
        )
    return view


def views(db: Session, user_id: uuid.UUID, loans: Sequence[Loan] | None = None) -> list[LoanView]:
    """Every loan of the user (or `loans`), active first, then by start, newest first."""
    if loans is None:
        loans = db.scalars(select(Loan).where(Loan.user_id == user_id)).all()
    ids = [loan.id for loan in loans]
    rows: dict[uuid.UUID, list[Transaction]] = {}
    if ids:
        for txn in db.scalars(
            select(Transaction)
            .where(Transaction.user_id == user_id, Transaction.loan_id.in_(ids))
            .order_by(Transaction.txn_date, Transaction.row_no)
        ):
            if txn.loan_id is not None:
                rows.setdefault(txn.loan_id, []).append(txn)
    covered = coverage_ends(db, user_id)
    out = [view_of(loan, rows.get(loan.id, []), covered) for loan in loans]
    return sorted(
        out,
        key=lambda v: (
            v.loan.status != LoanStatus.ACTIVE.value,
            -(v.loan.start_date or dt.date.min).toordinal(),
            v.loan.lender.casefold(),
        ),
    )


def get_loan(db: Session, user_id: uuid.UUID, loan_id: uuid.UUID) -> Loan | None:
    return db.scalars(select(Loan).where(Loan.user_id == user_id, Loan.id == loan_id)).first()


def _mark_edited(loan: Loan, name: str) -> None:
    if name not in (loan.edited or ()):
        loan.edited = [*(loan.edited or ()), name]


def update(db: Session, user_id: uuid.UUID, loan: Loan, changes: dict[str, Any]) -> LoanView:
    """Apply the user's changes (`EDITABLE` fields, `status`, `still_active`). Commits."""
    for name in EDITABLE:
        if name in changes:
            setattr(loan, name, changes[name])
            _mark_edited(loan, name)
    view = views(db, user_id, [loan])[0]
    status = changes.get("status")
    if status == LoanStatus.CLOSED.value:
        loan.status, loan.closed_reason = LoanStatus.CLOSED.value, ClosedReason.USER.value
        loan.closed_on = view.last_payment or dt.datetime.now(dt.UTC).date()
        _mark_edited(loan, "status")
    elif status == LoanStatus.ACTIVE.value:
        loan.status, loan.closed_reason, loan.closed_on = LoanStatus.ACTIVE.value, None, None
        _mark_edited(loan, "status")
    if changes.get("still_active"):
        loan.active_confirmed_on = view.covered_to or dt.datetime.now(dt.UTC).date()
    db.flush()
    view = views(db, user_id, [loan])[0]
    db.commit()
    return view


def merge(db: Session, user_id: uuid.UUID, loan: Loan, into: Loan) -> LoanView:
    """Move `loan`'s rows and keys into `into` and delete it; then work the loans out again.
    Commits."""
    if loan.id == into.id:
        raise LoanError("Pick another loan to merge into.")
    for txn in db.scalars(
        select(Transaction).where(Transaction.user_id == user_id, Transaction.loan_id == loan.id)
    ):
        txn.loan_id = into.id
    into.match_keys = [*into.match_keys, *(k for k in loan.match_keys if k not in into.match_keys)]
    db.delete(loan)
    db.flush()
    detect_loans(db, user_id)
    view = views(db, user_id, [into])[0]
    db.commit()
    return view

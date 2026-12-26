"""Loans (S-34.19, `app.loans`).

    GET   /loans                  the user's loans: active first, then closed, with their figures
    PATCH /loans/{id}             change a loan's details, close or reopen it, or say it is still
                                  running
    POST  /loans/{id}/merge       merge it into another loan: `{"into": "<id>"}`

The user's own data only: none of these answers while an admin views as a user, and the admin has
no other way to read loans (§13).
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi import status as http
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.auth.deps import CurrentUser, UserDB
from app.loans import service
from app.loans.service import LoanError, LoanView
from app.models import LoanKind, LoanStatus

router = APIRouter(prefix="/loans", tags=["loans"], responses={401: {}})

NOT_FOUND = "Loan not found."
LENDER_MAX = 100


class MonthOut(BaseModel):
    month: str  # YYYY-MM
    amount: Decimal
    amount_aed: Decimal | None


class LoanOut(BaseModel):
    id: uuid.UUID
    lender: str
    loan_last4: str | None
    kind: LoanKind
    currency: str
    start_date: dt.date | None
    amount: Decimal | None
    amount_aed: Decimal | None
    monthly_payment: Decimal | None
    monthly_payment_aed: Decimal | None
    rate: Decimal | None
    status: LoanStatus
    closed_on: dt.date | None
    closed_reason: str | None
    paid: Decimal
    paid_aed: Decimal | None
    left: Decimal | None
    left_aed: Decimal | None
    payments: int
    last_payment: dt.date | None
    next_payment: dt.date | None
    needs_check: bool
    edited: list[str]
    months: list[MonthOut]

    @classmethod
    def of(cls, view: LoanView) -> "LoanOut":
        loan = view.loan
        return cls(
            id=loan.id,
            lender=loan.lender,
            loan_last4=loan.loan_last4,
            kind=LoanKind(loan.kind),
            currency=loan.currency,
            start_date=loan.start_date,
            amount=loan.amount,
            amount_aed=view.amount_aed,
            monthly_payment=loan.monthly_payment,
            monthly_payment_aed=view.monthly_payment_aed,
            rate=loan.rate,
            status=LoanStatus(loan.status),
            closed_on=loan.closed_on,
            closed_reason=loan.closed_reason,
            paid=view.paid,
            paid_aed=view.paid_aed,
            left=view.left,
            left_aed=view.left_aed,
            payments=view.payments,
            last_payment=view.last_payment,
            next_payment=view.next_payment,
            needs_check=view.needs_check,
            edited=list(loan.edited or ()),
            months=[
                MonthOut(month=m.month, amount=m.amount, amount_aed=m.amount_aed)
                for m in view.months
            ],
        )


class LoanEdit(BaseModel):
    """Only the fields sent change. A detail the user sets is kept from then on."""

    model_config = ConfigDict(extra="forbid")

    lender: str | None = Field(default=None, max_length=LENDER_MAX)
    kind: LoanKind | None = None
    amount: Decimal | None = Field(default=None, gt=0, max_digits=14, decimal_places=2)
    monthly_payment: Decimal | None = Field(default=None, gt=0, max_digits=14, decimal_places=2)
    rate: Decimal | None = Field(default=None, ge=0, lt=100, max_digits=5, decimal_places=2)
    start_date: dt.date | None = None
    status: Literal["active", "closed"] | None = None
    still_active: bool | None = None

    @field_validator("lender")
    @classmethod
    def _lender(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = " ".join(value.split())
        if not value:
            raise ValueError("Enter the lender.")
        return value


class MergeIn(BaseModel):
    into: uuid.UUID


@router.get("", response_model=list[LoanOut])
def get_loans(user: CurrentUser, db: UserDB) -> list[LoanOut]:
    return [LoanOut.of(v) for v in service.views(db, user.id)]


@router.patch("/{loan_id}", response_model=LoanOut)
def patch_loan(loan_id: uuid.UUID, body: LoanEdit, user: CurrentUser, db: UserDB) -> LoanOut:
    loan = service.get_loan(db, user.id, loan_id)
    if loan is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    changes = {name: getattr(body, name) for name in body.model_fields_set}
    if "lender" in changes and changes["lender"] is None:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, "Enter the lender.")
    if "kind" in changes:
        if changes["kind"] is None:
            raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, "Pick the kind of loan.")
        changes["kind"] = changes["kind"].value
    return LoanOut.of(service.update(db, user.id, loan, changes))


@router.post("/{loan_id}/merge", response_model=LoanOut)
def merge_loan(loan_id: uuid.UUID, body: MergeIn, user: CurrentUser, db: UserDB) -> LoanOut:
    loan = service.get_loan(db, user.id, loan_id)
    into = service.get_loan(db, user.id, body.into)
    if loan is None or into is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    try:
        return LoanOut.of(service.merge(db, user.id, loan, into))
    except LoanError as exc:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None

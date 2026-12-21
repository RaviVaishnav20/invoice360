"""The contracts API (S-21.4).

    GET /contracts/{id}   one contract: its terms, the dates worked out from them, its document
    PUT /contracts/{id}   save the whole form; every changed value becomes a correction

The signed-in user's own contracts only, read in their row-level-security scope. An admin's "view
as" never opens a contract: it sees only what the Subscriptions list shows of one (provider, plan,
fee and dates, from `admin_spending_contracts`), never its account number or document.
"""

import datetime as dt
import uuid
from decimal import Decimal

from fastapi import APIRouter, HTTPException
from fastapi import status as http
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.deps import CurrentUser, UserDB
from app.contracts.service import (
    ContractEdit,
    NotEditable,
    apply_edit,
    document_status,
    get_contract,
)
from app.contracts.terms import notice_by
from app.models import Contract

router = APIRouter(prefix="/contracts", tags=["contracts"], responses={401: {}})

NOT_FOUND = "Contract not found."
NOT_EDITABLE = "This contract is being read again. Try again in a moment."


class ContractOut(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    document_status: str
    provider: str | None
    service: str | None
    plan: str | None
    fee: Decimal | None
    currency: str | None
    fee_period: str | None
    fee_aed: Decimal | None  # None: no fee, or no rate for its currency yet
    start_date: dt.date | None
    min_term_months: int | None
    end_date: dt.date | None
    end_date_estimated: bool  # worked out from the start date and the term
    notice_days: int | None
    notice_by: dt.date | None  # the last day to give notice, when it renews on its own
    auto_renews: bool | None
    early_termination_fee: Decimal | None
    account_last4: str | None
    reviewed: bool


def contract_out(db: Session, contract: Contract) -> ContractOut:
    return ContractOut(
        id=contract.id,
        document_id=contract.document_id,
        document_status=document_status(db, contract),
        provider=contract.provider,
        service=contract.service,
        plan=contract.plan,
        fee=contract.fee,
        currency=contract.currency,
        fee_period=contract.fee_period,
        fee_aed=contract.fee_aed,
        start_date=contract.start_date,
        min_term_months=contract.min_term_months,
        end_date=contract.end_date,
        end_date_estimated=contract.end_date_estimated,
        notice_days=contract.notice_days,
        notice_by=notice_by(contract.end_date, contract.notice_days, contract.auto_renews),
        auto_renews=contract.auto_renews,
        early_termination_fee=contract.early_termination_fee,
        account_last4=contract.account_last4,
        reviewed=contract.reviewed_at is not None,
    )


def _found(db: Session, user_id: uuid.UUID, contract_id: uuid.UUID) -> Contract:
    contract = get_contract(db, user_id, contract_id)
    if contract is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    return contract


@router.get("/{contract_id}", response_model=ContractOut, responses={404: {}})
def read_contract(contract_id: uuid.UUID, user: CurrentUser, db: UserDB) -> ContractOut:
    return contract_out(db, _found(db, user.id, contract_id))


@router.put("/{contract_id}", response_model=ContractOut, responses={404: {}, 409: {}, 422: {}})
def save_contract_edit(
    contract_id: uuid.UUID, edit: ContractEdit, user: CurrentUser, db: UserDB
) -> ContractOut:
    """Save the whole form. Every changed value becomes a correction; the contract is reviewed."""
    contract = _found(db, user.id, contract_id)
    try:
        apply_edit(db, contract, edit)
    except NotEditable:
        db.rollback()
        raise HTTPException(http.HTTP_409_CONFLICT, NOT_EDITABLE) from None
    db.commit()
    db.refresh(contract)
    return contract_out(db, contract)

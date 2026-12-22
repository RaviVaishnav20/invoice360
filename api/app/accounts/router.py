"""Accounts and cards (S-24.1, architecture §9.1).

    GET    /accounts          the signed-in user's accounts, active first
    POST   /accounts          add one
    PUT    /accounts/{id}     edit one; archive and restore set `status`
    GET    /accounts/coverage month by month, which months each account's statements cover

The user's own data only: none of these answers while an admin views as a user (§13), and the
admin has no other way to read accounts.
"""

import uuid
from datetime import date, datetime

from fastapi import APIRouter, HTTPException
from fastapi import status as http
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.accounts.service import (
    AccountError,
    AccountFields,
    create_account,
    get_account,
    list_accounts,
    update_account,
)
from app.auth.deps import CurrentUser, UserDB
from app.models import AccountStatus, AccountType
from app.profile import DisplayCurrency, HomeCountry
from app.statements.coverage import MonthStatus, coverage

router = APIRouter(tags=["accounts"], responses={401: {}})

NOT_FOUND = "Account not found."


class AccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    bank: str
    country: str
    type: AccountType
    last4: str | None
    currency: str
    nickname: str | None
    card_member: str | None
    type_key: str | None
    status: AccountStatus
    created_at: datetime


def _optional(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


class AccountIn(BaseModel):
    bank: str = Field(min_length=1, max_length=100)
    country: HomeCountry
    type: AccountType
    # Checked by the service, which refuses a full number without repeating it.
    last4: str | None = Field(default=None, max_length=64)
    currency: DisplayCurrency
    nickname: str | None = Field(default=None, max_length=100)
    card_member: str | None = Field(default=None, max_length=100)

    @field_validator("bank")
    @classmethod
    def _bank(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("Enter the bank.")
        return value

    @field_validator("nickname", "card_member")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        return _optional(value)

    def fields(self) -> AccountFields:
        return AccountFields(
            bank=self.bank,
            country=self.country,
            type=self.type,
            last4=self.last4,
            currency=self.currency,
            nickname=self.nickname,
            card_member=self.card_member,
        )


class AccountEdit(AccountIn):
    status: AccountStatus = AccountStatus.ACTIVE


@router.get("/accounts", response_model=list[AccountOut])
def get_accounts(user: CurrentUser, db: UserDB) -> list[AccountOut]:
    return [AccountOut.model_validate(a) for a in list_accounts(db, user.id)]


class MonthOut(BaseModel):
    month: str  # YYYY-MM
    status: MonthStatus
    days_covered: int
    days: int


class GapOut(BaseModel):
    start: str  # YYYY-MM
    end: str  # YYYY-MM
    status: MonthStatus  # partial or missing
    months: int


class CoverageOut(BaseModel):
    account_id: uuid.UUID
    months: list[MonthOut]
    gaps: list[GapOut]


def _month(day: date) -> str:
    return day.strftime("%Y-%m")


@router.get("/accounts/coverage", response_model=list[CoverageOut])
def get_coverage(user: CurrentUser, db: UserDB) -> list[CoverageOut]:
    """Per account with a statement: each month covered, partial or missing, and the gaps."""
    return [
        CoverageOut(
            account_id=c.account_id,
            months=[
                MonthOut(
                    month=_month(m.month),
                    status=m.status,
                    days_covered=m.days_covered,
                    days=m.days,
                )
                for m in c.months
            ],
            gaps=[
                GapOut(start=_month(g.start), end=_month(g.end), status=g.status, months=g.months)
                for g in c.gaps
            ],
        )
        for c in coverage(db, user.id)
    ]


@router.post(
    "/accounts", response_model=AccountOut, status_code=http.HTTP_201_CREATED, responses={400: {}}
)
def add_account(body: AccountIn, user: CurrentUser, db: UserDB) -> AccountOut:
    try:
        account = create_account(db, user.id, body.fields())
    except AccountError as exc:
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    return AccountOut.model_validate(account)


@router.put("/accounts/{account_id}", response_model=AccountOut, responses={400: {}, 404: {}})
def edit_account(
    account_id: uuid.UUID, body: AccountEdit, user: CurrentUser, db: UserDB
) -> AccountOut:
    account = get_account(db, user.id, account_id)
    if account is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    try:
        account = update_account(db, account, body.fields(), body.status)
    except AccountError as exc:
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    return AccountOut.model_validate(account)

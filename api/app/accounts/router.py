"""Accounts and cards (S-24.1, architecture §9.1).

    GET    /accounts          the signed-in user's accounts, active first
    POST   /accounts          add one
    PUT    /accounts/{id}     edit one; archive and restore set `status`
    GET    /accounts/{id}/merge-preview?into={kept}  what merging it into `kept` would move
    POST   /accounts/{id}/merge  merge it into another account and delete it (S-34.18,
                              `app.accounts.merge`)
    GET    /accounts/coverage month by month, which months each account's statements cover
    GET    /accounts/summary  per account: spend, income vs spend, balances, card due, fees, money
                              moved between own accounts (S-29.2, `app.accounts.summary`)
    GET    /accounts/paid-from the Overview's "Paid from": spend by the account or card that paid

The user's own data only: none of these answers while an admin views as a user (§13), and the
admin has no other way to read accounts.
"""

import uuid
from datetime import date, datetime, tzinfo
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from fastapi import status as http
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.accounts import merge as merging
from app.accounts import summary
from app.accounts.service import (
    AccountError,
    AccountFields,
    create_account,
    get_account,
    list_accounts,
    update_account,
)
from app.auth.deps import CurrentUser, UserDB
from app.clock import DEFAULT_TZ, UserTimeZone
from app.fx.convert import FILS
from app.models import Account, AccountStatus, AccountType
from app.overview import service as overview_service
from app.overview.router import OverviewFilters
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


class MergePreviewOut(BaseModel):
    statements: int
    transactions: int
    invoices: int
    documents: int
    password_moves: bool
    password_dropped: bool
    transfers: int


class MergeIn(BaseModel):
    into: uuid.UUID


def _merge_pair(
    db: UserDB, user: CurrentUser, account_id: uuid.UUID, into: uuid.UUID
) -> tuple[Account, Account]:
    merged = get_account(db, user.id, account_id)
    kept = get_account(db, user.id, into)
    if merged is None or kept is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    return merged, kept


@router.get(
    "/accounts/{account_id}/merge-preview",
    response_model=MergePreviewOut,
    responses={400: {}, 404: {}},
)
def get_merge_preview(
    account_id: uuid.UUID, into: uuid.UUID, user: CurrentUser, db: UserDB
) -> MergePreviewOut:
    merged, kept = _merge_pair(db, user, account_id, into)
    try:
        found = merging.preview(db, merged, kept)
    except merging.MergeError as exc:
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    return MergePreviewOut.model_validate(found, from_attributes=True)


@router.post(
    "/accounts/{account_id}/merge", response_model=AccountOut, responses={400: {}, 404: {}}
)
def merge_account(
    account_id: uuid.UUID, body: MergeIn, user: CurrentUser, db: UserDB
) -> AccountOut:
    merged, kept = _merge_pair(db, user, account_id, body.into)
    try:
        kept = merging.merge(db, user, merged, kept)
    except merging.MergeError as exc:
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    return AccountOut.model_validate(kept)


BAD_RANGE = "The start date must be on or before the end date."


def _range(
    date_from: date | None, date_to: date | None, tz: tzinfo = DEFAULT_TZ
) -> tuple[date, date]:
    """The range asked for; by default the last 12 calendar months, as the Overview."""
    default_from, default_to = overview_service.default_range(overview_service.today(tz))
    start, end = date_from or default_from, date_to or default_to
    if start > end:
        raise HTTPException(http.HTTP_400_BAD_REQUEST, BAD_RANGE)
    return start, end


class Amount(BaseModel):
    aed: Decimal
    display: Decimal | None  # in the user's display currency; None when there's no rate


class PaidFromSliceOut(BaseModel):
    # An account's id, "cash" (invoices paid in cash), "unlinked" (not linked to an account) or
    # "awaiting" (an unlinked invoice after the newest statement: no statement yet, S-35.8)
    key: str
    name: str
    account_type: AccountType | None
    amount: Amount
    # What is behind the amount (S-34.9): `GET /invoices?behind=account:<key>` lists them.
    invoices: int
    bank_rows: int


class PaidFromOut(BaseModel):
    date_from: date
    date_to: date
    display_currency: str
    items: list[PaidFromSliceOut]


@router.get("/accounts/paid-from", response_model=PaidFromOut, responses={400: {}})
def get_paid_from(
    user: CurrentUser,
    db: UserDB,
    filters: OverviewFilters,
    date_from: date | None = None,
    date_to: date | None = None,
    country: Annotated[list[str] | None, Query()] = None,
) -> PaidFromOut:
    """Spend in the range by who paid it; adds up to the Overview's spend for the same filters
    (S-34.4 `exclude_*` included)."""
    start, end = _range(date_from, date_to)
    items = summary.paid_from(
        db, user.id, user.display_currency, start, end, country or (), filters
    )
    return PaidFromOut(
        date_from=start,
        date_to=end,
        display_currency=user.display_currency,
        items=[
            PaidFromSliceOut(
                key=str(s.key),
                name=s.name,
                account_type=AccountType(s.account_type) if s.account_type else None,
                amount=Amount(aed=s.money.aed, display=s.money.display),
                invoices=s.invoices,
                bank_rows=s.bank_rows,
            )
            for s in items
        ],
    )


class MonthFiguresOut(BaseModel):
    month: str  # YYYY-MM
    spend_aed: Decimal
    income_aed: Decimal


class BalanceOut(BaseModel):
    month: str  # YYYY-MM
    on: date  # the day the balance was printed for
    balance: Decimal  # in the account's currency
    balance_aed: Decimal | None


class CardDueOut(BaseModel):
    statement_id: uuid.UUID
    statement_date: date | None
    due_date: date
    currency: str
    total_due: Decimal | None
    total_due_aed: Decimal | None
    minimum_due: Decimal | None
    minimum_due_aed: Decimal | None
    credit_limit: Decimal | None
    paid: Decimal  # card payments since the statement date, in the card's currency
    is_paid: bool


class FeesOut(BaseModel):
    bank_aed: Decimal
    interest_aed: Decimal
    fx_aed: Decimal


class MovedOut(BaseModel):
    account_id: uuid.UUID
    name: str
    sent_aed: Decimal
    received_aed: Decimal
    count: int
    cost_aed: Decimal


class AccountSummaryOut(BaseModel):
    account_id: uuid.UUID
    spend_aed: Decimal  # in the range
    this_month_aed: Decimal
    months: list[MonthFiguresOut]
    balances: list[BalanceOut]  # accounts that aren't credit cards; months with a balance only
    card_due: CardDueOut | None
    fees: FeesOut
    moved: list[MovedOut]


class AccountSummariesOut(BaseModel):
    date_from: date
    date_to: date
    accounts: list[AccountSummaryOut]


def _fils(amount: Decimal) -> Decimal:
    return amount.quantize(FILS, rounding=ROUND_HALF_UP)


def _fils_or_none(amount: Decimal | None) -> Decimal | None:
    return None if amount is None else _fils(amount)


@router.get("/accounts/summary", response_model=AccountSummariesOut, responses={400: {}})
def get_summary(
    user: CurrentUser,
    db: UserDB,
    tz: UserTimeZone,
    date_from: date | None = None,
    date_to: date | None = None,
) -> AccountSummariesOut:
    """Each active account's figures in the range (S-29.2); "due in N days" counts from the
    user's today (S-36.10)."""
    start, end = _range(date_from, date_to, tz)
    found = summary.account_summaries(db, user.id, start, end, overview_service.today(tz))
    out = []
    for s in found:
        due = s.card_due
        out.append(
            AccountSummaryOut(
                account_id=s.account.id,
                spend_aed=_fils(s.spend),
                this_month_aed=_fils(s.this_month),
                months=[
                    MonthFiguresOut(
                        month=_month(m.month), spend_aed=_fils(m.spend), income_aed=_fils(m.income)
                    )
                    for m in s.months
                ],
                balances=[
                    BalanceOut(
                        month=_month(b.month),
                        on=b.on,
                        balance=b.balance,
                        balance_aed=_fils_or_none(b.balance_aed),
                    )
                    for b in s.balances
                ],
                card_due=None
                if due is None
                else CardDueOut(
                    statement_id=due.statement_id,
                    statement_date=due.statement_date,
                    due_date=due.due_date,
                    currency=due.currency,
                    total_due=due.total_due,
                    total_due_aed=due.aed(db, due.total_due),
                    minimum_due=due.minimum_due,
                    minimum_due_aed=due.aed(db, due.minimum_due),
                    credit_limit=due.credit_limit,
                    paid=due.paid,
                    is_paid=due.is_paid,
                ),
                fees=FeesOut(
                    bank_aed=_fils(s.fees.bank),
                    interest_aed=_fils(s.fees.interest),
                    fx_aed=_fils(s.fees.fx),
                ),
                moved=[
                    MovedOut(
                        account_id=m.account_id,
                        name=m.name,
                        sent_aed=_fils(m.sent),
                        received_aed=_fils(m.received),
                        count=m.count,
                        cost_aed=_fils(m.cost),
                    )
                    for m in s.moved
                ],
            )
        )
    return AccountSummariesOut(date_from=start, date_to=end, accounts=out)

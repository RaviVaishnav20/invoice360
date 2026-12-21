"""The Recurring tab's API (S-21.1).

    GET /recurring   monthly consumables spend for the last 12 months, next month's estimate and
                     the top recurring products. How it's counted: `app.recurring.service`.

During an admin's "view as" (S-15.2) it shows the viewed user's numbers, read from the admin
spending views as `app_admin`.
"""

import datetime as dt
import uuid
from decimal import Decimal

from fastapi import APIRouter
from pydantic import BaseModel

from app.admin.view_as import view_as_allowed
from app.auth.deps import Spending, UserDB
from app.overview.router import Amount
from app.overview.service import Money
from app.recurring import service

router = APIRouter(prefix="/recurring", tags=["recurring"], responses={401: {}})


class MonthOut(BaseModel):
    month: dt.date  # the first of the month
    amount: Amount
    partial: bool  # this month, still going


class EstimateOut(BaseModel):
    month: dt.date  # the month estimated
    amount: Amount
    based_on: list[dt.date]  # the complete months averaged (1 to 3)


class ProductOut(BaseModel):
    id: uuid.UUID
    name: str
    unit: str | None
    purchases: int
    avg_gap_days: Decimal
    last_bought_on: dt.date
    monthly: Amount | None  # None: no complete month since it was first bought


class RecurringOut(BaseModel):
    display_currency: str
    months: list[MonthOut]
    estimate: EstimateOut | None
    products: list[ProductOut]


def _amount(money: Money) -> Amount:
    return Amount(aed=money.aed, display=money.display)


@router.get("", response_model=RecurringOut)
@view_as_allowed
def get_recurring(scope: Spending, db: UserDB) -> RecurringOut:
    with scope.reading(db):
        result = service.recurring_spend(db, scope.user_id, scope.display_currency, scope.source)
    estimate = result.estimate
    return RecurringOut(
        display_currency=result.display_currency,
        months=[
            MonthOut(month=m.month, amount=_amount(m.money), partial=m.partial)
            for m in result.months
        ],
        estimate=EstimateOut(
            month=estimate.month, amount=_amount(estimate.money), based_on=estimate.based_on
        )
        if estimate
        else None,
        products=[
            ProductOut(
                id=p.product_id,
                name=p.name,
                unit=p.unit,
                purchases=p.purchases,
                avg_gap_days=p.avg_gap_days,
                last_bought_on=p.last_bought_on,
                monthly=_amount(p.monthly) if p.monthly else None,
            )
            for p in result.products
        ],
    )

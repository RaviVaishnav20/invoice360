"""The Recurring tab's API (S-21.1).

    GET /recurring   monthly consumables spend for the last 12 months, next month's estimate and
                     the top recurring products. How it's counted: `app.recurring.service`.
    GET /recurring/products/{product_id}/prices
                     a product's price per L, kg or piece over the last 12 months and its average
                     price per store over the last 90 days (S-21.2, `app.recurring.prices`). 404
                     when the user has never bought it.

During an admin's "view as" (S-15.2) it shows the viewed user's numbers, read from the admin
spending views as `app_admin`.
"""

import datetime as dt
import uuid
from decimal import Decimal

from fastapi import APIRouter, HTTPException
from fastapi import status as http
from pydantic import BaseModel

from app.admin.view_as import view_as_allowed
from app.auth.deps import Spending, UserDB
from app.overview.router import Amount
from app.overview.service import Money
from app.recurring import prices, service

router = APIRouter(prefix="/recurring", tags=["recurring"], responses={401: {}})

PRODUCT_NOT_FOUND = "Product not found."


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


# --- Price trends and stores (S-21.2) ---


class PricePointOut(BaseModel):
    date: dt.date
    invoice_id: uuid.UUID
    merchant: str | None
    quantity: Decimal  # in the product's unit
    paid: Amount
    unit_price: Amount


class StorePriceOut(BaseModel):
    merchant_id: uuid.UUID | None
    merchant: str | None
    unit_price: Amount
    purchases: int
    vs_cheapest_pct: Decimal


class ProductPricesOut(BaseModel):
    id: uuid.UUID
    name: str
    unit: str  # L, kg or pcs
    display_currency: str
    points: list[PricePointOut]  # by date
    stores: list[StorePriceOut]  # cheapest first
    stores_since: dt.date


@router.get("/products/{product_id}/prices", response_model=ProductPricesOut, responses={404: {}})
@view_as_allowed
def get_product_prices(product_id: uuid.UUID, scope: Spending, db: UserDB) -> ProductPricesOut:
    try:
        with scope.reading(db):
            result = prices.product_prices(
                db, scope.user_id, product_id, scope.display_currency, scope.source
            )
    except prices.ProductNotFound:
        raise HTTPException(http.HTTP_404_NOT_FOUND, PRODUCT_NOT_FOUND) from None
    return ProductPricesOut(
        id=result.product_id,
        name=result.name,
        unit=result.unit,
        display_currency=result.display_currency,
        points=[
            PricePointOut(
                date=p.day,
                invoice_id=p.invoice_id,
                merchant=p.merchant,
                quantity=p.quantity,
                paid=_amount(p.paid),
                unit_price=_amount(p.unit_price),
            )
            for p in result.points
        ],
        stores=[
            StorePriceOut(
                merchant_id=s.merchant_id,
                merchant=s.merchant,
                unit_price=_amount(s.unit_price),
                purchases=s.purchases,
                vs_cheapest_pct=s.vs_cheapest_pct,
            )
            for s in result.stores
        ],
        stores_since=result.stores_since,
    )

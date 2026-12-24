"""The Overview tab's API (S-14.2).

    GET /overview   spend this month, year to date and in a date range, read from the spend
                    ledger (S-29.1); a 12-month trend; spend by category (top level, or the
                    sub-categories of `category_id`; the top level also has "Cash
                    (unaccounted)", S-27.4), by merchant (top 10) and by country; recent
                    purchases (invoices and statement rows); alert counts

Filters: `date_from` and `date_to` (default: the last 12 calendar months) and `country`
(repeatable).
The country filter applies everywhere except the alerts; the date range applies to the range total,
the breakdowns and the recent purchases, not to the this-month and year-to-date cards. The trend
covers the 12 months ending with `date_to`'s month. How spend is counted: `app.overview.service`.

During an admin's "view as" (S-15.2) it shows the viewed user's Overview, read from the admin
spending views as `app_admin`.
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel

from app.admin.view_as import view_as_allowed
from app.auth.deps import Spending, UserDB
from app.overview import service
from app.overview.service import BadRange, CategoryNotFound, Money

router = APIRouter(prefix="/overview", tags=["overview"], responses={401: {}})

BAD_RANGE = "The start date must be on or before the end date."
CATEGORY_NOT_FOUND = "Category not found."
CASH_UNACCOUNTED = "Cash (unaccounted)"


class Amount(BaseModel):
    aed: Decimal
    # In the user's display currency, for display only; None when there's no rate for it.
    display: Decimal | None


class Cards(BaseModel):
    this_month: Amount
    year_to_date: Amount
    in_range: Amount
    purchase_count: int  # invoices and statement rows in the range (S-29.1)


class TrendPoint(BaseModel):
    month: dt.date  # the first of the month
    amount: Amount


class CategoryRef(BaseModel):
    id: uuid.UUID
    name: str


class CategorySlice(BaseModel):
    id: uuid.UUID | None  # None: uncategorised, or unaccounted cash
    name: str | None
    # Cash withdrawn and not matched by cash receipts (S-27.4): "Cash (unaccounted)", top level only
    cash_unaccounted: bool = False
    has_children: bool  # can be drilled into
    amount: Amount


class Categories(BaseModel):
    parent: CategoryRef | None  # None: top level
    items: list[CategorySlice]


class MerchantSlice(BaseModel):
    id: uuid.UUID | None
    name: str | None  # None: unknown merchant
    country: str | None  # tells apart merchants of the same name
    amount: Amount


class CountrySlice(BaseModel):
    country: str | None
    amount: Amount


class RecentPurchase(BaseModel):
    id: uuid.UUID  # the invoice, or the statement row
    kind: str  # invoice or statement
    invoice_id: uuid.UUID | None  # the invoice to open; None for a statement row
    date: dt.date
    merchant: str | None
    currency: str | None
    grand_total: Decimal | None
    grand_total_aed: Decimal
    grand_total_display: Decimal | None


class Alerts(BaseModel):
    needs_review: int
    possible_duplicates: int
    not_converted: int  # invoices and statement rows left out: no AED rate yet
    possible_double_counts: int  # charges with a suggested invoice, both still counted


class OverviewOut(BaseModel):
    date_from: dt.date
    date_to: dt.date
    display_currency: str
    cards: Cards
    trend: list[TrendPoint]
    categories: Categories
    merchants: list[MerchantSlice]
    countries: list[CountrySlice]
    recent: list[RecentPurchase]
    alerts: Alerts


def _amount(money: Money) -> Amount:
    return Amount(aed=money.aed, display=money.display)


@router.get("", response_model=OverviewOut)
@view_as_allowed
def get_overview(
    scope: Spending,
    db: UserDB,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    country: Annotated[list[str] | None, Query()] = None,
    category_id: uuid.UUID | None = None,
) -> OverviewOut:
    try:
        with scope.reading(db):
            result = service.overview(
                db,
                scope.user_id,
                scope.display_currency,
                date_from,
                date_to,
                country or (),
                category_id,
                scope.source,
            )
    except BadRange:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, BAD_RANGE) from None
    except CategoryNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, CATEGORY_NOT_FOUND) from None
    parent = result.category_parent
    return OverviewOut(
        date_from=result.date_from,
        date_to=result.date_to,
        display_currency=result.display_currency,
        cards=Cards(
            this_month=_amount(result.this_month),
            year_to_date=_amount(result.year_to_date),
            in_range=_amount(result.in_range),
            purchase_count=result.purchase_count,
        ),
        trend=[TrendPoint(month=month, amount=_amount(money)) for month, money in result.trend],
        categories=Categories(
            parent=CategoryRef(id=parent.id, name=parent.name) if parent else None,
            items=[
                CategorySlice(
                    id=node.id if node else None,
                    name=CASH_UNACCOUNTED if is_cash else node.name if node else None,
                    cash_unaccounted=is_cash,
                    has_children=drill,
                    amount=_amount(money),
                )
                for node, drill, money, is_cash in result.categories
            ],
        ),
        merchants=[
            MerchantSlice(id=key, name=name, country=country, amount=_amount(money))
            for key, name, country, money in result.merchants
        ],
        countries=[
            CountrySlice(country=key, amount=_amount(money)) for key, money in result.countries
        ],
        recent=[
            RecentPurchase(
                id=row["id"],
                kind=row["kind"],
                invoice_id=row["invoice_id"],
                date=row["date"],
                merchant=row["merchant"],
                currency=row["currency"],
                grand_total=row["grand_total"],
                grand_total_aed=row["aed"],
                grand_total_display=row["display"],
            )
            for row in result.recent
        ],
        alerts=Alerts(
            needs_review=result.needs_review,
            possible_duplicates=result.possible_duplicates,
            not_converted=result.not_converted,
            possible_double_counts=result.possible_double_counts,
        ),
    )

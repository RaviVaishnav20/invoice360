"""The Overview tab's API (S-14.2).

    GET /overview   spend this month, year to date and in a date range, read from the spend
                    ledger (S-29.1); a 12-month trend; spend by category (top level, or the
                    sub-categories of `category_id`; the top level also has "Cash
                    (unaccounted)", S-27.4), by merchant (top 10) and by country; recent
                    purchases (invoices and statement rows); alert counts

    GET /overview/options   what the filters can leave out: categories, the merchants with
                    spend in the range, and (the user only) accounts and cards (S-34.4)

Every category, merchant and country row also says how many invoices and bank and card rows are
behind its amount (S-34.9): `GET /invoices?behind=...` and `GET /transactions?behind=...` list
them (`app.overview.behind`).

Filters: `date_from` and `date_to` (default: the last 12 calendar months) and `country`
(repeatable).
The country filter applies everywhere except the alerts; the date range applies to the range total,
the breakdowns and the recent purchases, not to the this-month and year-to-date cards. The trend
covers the 12 months ending with `date_to`'s month. How spend is counted: `app.overview.service`.

What to leave out (S-34.4, repeatable, `app.overview.filters`): `exclude_transfers=true`,
`exclude_account` (an account id, `cash` or `unlinked`), `exclude_category` (an id, `none` or
`cash`) and `exclude_merchant` (an id or `name:<printed name>`). They apply to every figure,
the alerts included (but not the country, as before).

During an admin's "view as" (S-15.2) it shows the viewed user's Overview, read from the admin
spending views as `app_admin`. Account and transfer filters are refused there (403, §13).
"""

import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.accounts.attribution import CASH, UNLINKED
from app.admin.view_as import view_as_allowed
from app.admin.views import Source
from app.auth.deps import Spending, UserDB
from app.clock import UserTimeZone
from app.matching.paid_with import account_name
from app.models import Account
from app.overview import behind, service
from app.overview.behind import NAME
from app.overview.filters import CASH_CATEGORY, BadFilter, Filters, PrivateFilter
from app.overview.service import BadRange, CategoryNotFound, Money

router = APIRouter(prefix="/overview", tags=["overview"], responses={401: {}})

BAD_RANGE = "The start date must be on or before the end date."
CATEGORY_NOT_FOUND = "Category not found."
CASH_UNACCOUNTED = "Cash (unaccounted)"
BAD_FILTER = "One of the filters isn't valid."
PRIVATE_FILTER = "Account and transfer filters aren't available when viewing as a user."
CASH_LABEL = "Cash"
UNLINKED_LABEL = "Not linked to an account"


def overview_filters(
    exclude_transfers: bool = False,
    exclude_account: Annotated[list[str] | None, Query()] = None,
    exclude_category: Annotated[list[str] | None, Query()] = None,
    exclude_merchant: Annotated[list[str] | None, Query()] = None,
) -> Filters:
    """The Overview's `exclude_*` query parameters (S-34.4)."""
    try:
        return Filters.parse(
            exclude_transfers, exclude_account or (), exclude_category or (), exclude_merchant or ()
        )
    except BadFilter:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, BAD_FILTER) from None


OverviewFilters = Annotated[Filters, Depends(overview_filters)]

BAD_ROW = "That Overview row isn't valid."


@dataclass(frozen=True)
class BehindRow:
    """What a list's `behind` parameter asked for (S-34.9): what is behind the row, and the
    name of what the row names by id."""

    found: behind.Behind
    name: str | None


def behind_row(
    db: Session,
    source: Source,
    user_id: uuid.UUID,
    selector: str,
    filters: Filters,
    date_from: dt.date | None,
    date_to: dt.date | None,
    countries: Sequence[str],
    tz: dt.tzinfo,
) -> BehindRow:
    """For `GET /invoices` and `GET /transactions`: the Overview row named by `selector`, in the
    Overview's range (by default the last 12 months), countries and `exclude_*` filters. Run in
    the caller's reading scope. 422 for a bad selector, 403 for an account row or filter during
    "view as", 400 for a bad range."""
    try:
        row = behind.Row.parse(selector)
    except BadFilter:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, BAD_ROW) from None
    if source.views and (row.private or filters.private):
        raise HTTPException(status.HTTP_403_FORBIDDEN, PRIVATE_FILTER)
    default_from, default_to = service.default_range(service.today(tz))
    start, end = date_from or default_from, date_to or default_to
    if start > end:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, BAD_RANGE)
    found = behind.behind(db, source, user_id, countries, filters, start, end, row)
    return BehindRow(found, behind.row_name(db, source, user_id, row))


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


class RowCounts(BaseModel):
    """What is behind a row's amount (S-34.9, `app.overview.behind`): the row's link opens these."""

    invoices: int = 0
    bank_rows: int = 0  # bank and card rows (statement, cash and transfer-cost lines)


class CategorySlice(RowCounts):
    id: uuid.UUID | None  # None: uncategorised, or unaccounted cash
    name: str | None
    # Cash withdrawn and not matched by cash receipts (S-27.4): "Cash (unaccounted)", top level only
    cash_unaccounted: bool = False
    has_children: bool  # can be drilled into
    amount: Amount


class Categories(BaseModel):
    parent: CategoryRef | None  # None: top level
    items: list[CategorySlice]


class MerchantSlice(RowCounts):
    id: uuid.UUID | None
    name: str | None  # None: unknown merchant
    country: str | None  # tells apart merchants of the same name
    amount: Amount


class CountrySlice(RowCounts):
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
    possible_card_payments: int  # purchases that may have paid a card: asked (S-36.5)
    untyped: int  # statement rows not typed yet, so not counted (S-36.5)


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


def _counts(found: dict[Any, behind.Counts], key: Any) -> dict[str, int]:
    counts = found.get(key, behind.NO_COUNTS)
    return {"invoices": counts.invoices, "bank_rows": counts.bank_rows}


@router.get("", response_model=OverviewOut)
@view_as_allowed
def get_overview(
    scope: Spending,
    db: UserDB,
    filters: OverviewFilters,
    tz: UserTimeZone,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    country: Annotated[list[str] | None, Query()] = None,
    category_id: uuid.UUID | None = None,
) -> OverviewOut:
    if scope.source.views and filters.private:
        raise HTTPException(status.HTTP_403_FORBIDDEN, PRIVATE_FILTER)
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
                filters,
                tz,
            )
            counts = behind.row_counts(
                db,
                scope.source,
                scope.user_id,
                country or (),
                filters,
                result.date_from,
                result.date_to,
                category_id,
            )
    except PrivateFilter:
        raise HTTPException(status.HTTP_403_FORBIDDEN, PRIVATE_FILTER) from None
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
                    **_counts(
                        counts.categories,
                        CASH_CATEGORY if is_cash else node.id if node else None,
                    ),
                )
                for node, drill, money, is_cash in result.categories
            ],
        ),
        merchants=[
            MerchantSlice(
                id=key,
                name=name,
                country=country,
                amount=_amount(money),
                **_counts(counts.merchants, key if key is not None else (NAME, name)),
            )
            for key, name, country, money in result.merchants
        ],
        countries=[
            CountrySlice(country=key, amount=_amount(money), **_counts(counts.countries, key))
            for key, money in result.countries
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
            possible_card_payments=result.possible_card_payments,
            untyped=result.untyped,
        ),
    )


# --- Filter options (S-34.4) ---


class CategoryOption(BaseModel):
    id: uuid.UUID
    parent_id: uuid.UUID | None
    name: str


class MerchantOption(BaseModel):
    key: str  # the merchant's id, or "name:<printed name>" for a statement-only merchant
    name: str | None
    country: str | None
    amount: Amount


class AccountOption(BaseModel):
    key: str  # the account's id, "cash" or "unlinked"
    name: str
    account_type: str | None  # None for cash and unlinked


class OptionsOut(BaseModel):
    categories: list[CategoryOption]
    merchants: list[MerchantOption]  # with spend in the range, most first
    # None during "view as": accounts aren't the admin's to see (§13)
    accounts: list[AccountOption] | None


@router.get("/options", response_model=OptionsOut)
@view_as_allowed
def get_options(
    scope: Spending,
    db: UserDB,
    tz: UserTimeZone,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    country: Annotated[list[str] | None, Query()] = None,
) -> OptionsOut:
    try:
        with scope.reading(db):
            categories, merchants = service.filter_options(
                db,
                scope.user_id,
                scope.display_currency,
                date_from,
                date_to,
                country or (),
                scope.source,
                tz,
            )
            accounts = None if scope.source.views else _account_options(db, scope.user_id)
    except BadRange:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, BAD_RANGE) from None
    return OptionsOut(
        categories=[
            CategoryOption(id=c.id, parent_id=c.parent_id, name=c.name) for c in categories
        ],
        merchants=[
            MerchantOption(
                key=str(key) if key is not None else f"name:{name}",
                name=name,
                country=merchant_country,
                amount=_amount(money),
            )
            for key, name, merchant_country, money in merchants
            if key is not None or name
        ],
        accounts=accounts,
    )


def _account_options(db: UserDB, user_id: uuid.UUID) -> list[AccountOption]:
    accounts = db.scalars(
        select(Account).where(Account.user_id == user_id).order_by(Account.created_at, Account.id)
    ).all()
    return [
        *(
            AccountOption(key=str(a.id), name=account_name(a) or "", account_type=a.type)
            for a in accounts
        ),
        AccountOption(key=CASH, name=CASH_LABEL, account_type=None),
        AccountOption(key=UNLINKED, name=UNLINKED_LABEL, account_type=None),
    ]

"""The Insights API: dining, merchants and platforms (S-23.1). Trips have their own (`/trips`).

    GET /insights/dining     dining spend, visits, average bill, tips and service charges in the
                             range, and the same per month
    GET /insights/merchants  top merchants, and spend per platform and country
    GET /insights/tax        tax paid (GST parts, VAT) by country and month (S-23.2)
    GET /insights/tax.csv    the same as a CSV file, one row per country, currency and month

Filters: `date_from` and `date_to` (default: the last 12 calendar months). How spend is counted:
`app.insights.service`; tax: `app.insights.tax`.

During an admin's "view as" (S-15.2) it shows the viewed user's insights, read from the admin
spending views as `app_admin`.
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel

from app.admin.view_as import view_as_allowed
from app.auth.deps import Spending, UserDB
from app.insights import service, tax
from app.insights.service import BadRange, Tally
from app.overview.router import BAD_RANGE, Amount
from app.overview.service import Money

router = APIRouter(prefix="/insights", tags=["insights"], responses={401: {}})


class TallyOut(BaseModel):
    spend: Amount
    visits: int  # invoices with a positive amount: a refund isn't a visit
    average: Amount | None  # spend per visit; None with no visits


class DiningMonthOut(TallyOut):
    month: dt.date  # the first of the month


class DiningOut(TallyOut):
    date_from: dt.date
    date_to: dt.date
    display_currency: str
    tips: Amount
    service_charges: Amount
    months: list[DiningMonthOut]


class MerchantOut(TallyOut):
    id: uuid.UUID | None  # None: a merchant only statement rows name (S-29.1)
    name: str
    country: str | None  # tells apart merchants of the same name
    platform: str | None
    last_visit: dt.date | None  # None: refunds only in the range


class PlatformCountryOut(TallyOut):
    country: str | None
    currency: str | None  # the one currency its invoices are in; None when mixed
    original: Decimal | None  # spend as printed, in `currency`; None when mixed


class PlatformOut(TallyOut):
    name: str
    countries: list[PlatformCountryOut]  # most spend first


class MerchantsOut(BaseModel):
    date_from: dt.date
    date_to: dt.date
    display_currency: str
    merchants: list[MerchantOut]
    platforms: list[PlatformOut]  # platforms in several countries first


class TaxAmountOut(BaseModel):
    original: Decimal  # in the group's currency, as printed
    aed: Decimal  # at each invoice's own rate


class TaxTotalsOut(BaseModel):
    # By kind: cgst, sgst, igst, cess, gst (Indian GST not split), vat, tax (other countries).
    # Only the kinds seen; they add up to `total`.
    by_kind: dict[str, TaxAmountOut]
    total: TaxAmountOut
    invoices: int


class TaxMonthOut(TaxTotalsOut):
    month: dt.date  # the first of the month


class TaxGroupOut(TaxTotalsOut):
    country: str | None
    currency: str | None
    kinds: list[str]  # the kinds seen in the group, in a fixed order
    months: list[TaxMonthOut]  # oldest first, only months with tax


class TaxOut(BaseModel):
    date_from: dt.date
    date_to: dt.date
    total_aed: Decimal
    groups: list[TaxGroupOut]  # one per country and currency, most tax first


def _amount(money: Money) -> Amount:
    rounded = money.rounded()
    return Amount(aed=rounded.aed, display=rounded.display)


def _tally(tally: Tally) -> dict[str, Any]:
    average = tally.average
    return {
        "spend": _amount(tally.spend),
        "visits": tally.visits,
        "average": _amount(average) if average else None,
    }


@router.get("/dining", response_model=DiningOut)
@view_as_allowed
def get_dining(
    scope: Spending,
    db: UserDB,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
) -> DiningOut:
    try:
        with scope.reading(db):
            result = service.dining(
                db, scope.user_id, scope.display_currency, date_from, date_to, scope.source
            )
    except BadRange:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, BAD_RANGE) from None
    return DiningOut(
        date_from=result.date_from,
        date_to=result.date_to,
        display_currency=result.display_currency,
        tips=_amount(result.tips),
        service_charges=_amount(result.service_charges),
        months=[DiningMonthOut(month=m.month, **_tally(m.tally)) for m in result.months],
        **_tally(result.tally),
    )


@router.get("/merchants", response_model=MerchantsOut)
@view_as_allowed
def get_merchants(
    scope: Spending,
    db: UserDB,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
) -> MerchantsOut:
    try:
        with scope.reading(db):
            result = service.merchants(
                db, scope.user_id, scope.display_currency, date_from, date_to, scope.source
            )
    except BadRange:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, BAD_RANGE) from None
    return MerchantsOut(
        date_from=result.date_from,
        date_to=result.date_to,
        display_currency=result.display_currency,
        merchants=[
            MerchantOut(
                id=row.id,
                name=row.name,
                country=row.country,
                platform=row.platform,
                last_visit=row.last_visit,
                **_tally(row.tally),
            )
            for row in result.top
        ],
        platforms=[
            PlatformOut(
                name=platform.name,
                countries=[
                    PlatformCountryOut(
                        country=c.country,
                        currency=c.currency,
                        original=c.original if c.currency else None,
                        **_tally(c.tally),
                    )
                    for c in platform.countries
                ],
                **_tally(platform.tally),
            )
            for platform in result.platforms
        ],
    )


def _tax_amount(amount: tax.TaxAmount) -> TaxAmountOut:
    rounded = amount.rounded()
    return TaxAmountOut(original=rounded.original, aed=rounded.aed)


def _tax_totals(totals: tax.TaxTotals, invoices: int) -> dict[str, Any]:
    return {
        "by_kind": {
            kind: _tax_amount(totals.by_kind[kind]) for kind in tax.KINDS if kind in totals.by_kind
        },
        "total": _tax_amount(totals.total),
        "invoices": invoices,
    }


def _tax_paid(
    scope: Spending, db: UserDB, date_from: dt.date | None, date_to: dt.date | None
) -> tax.TaxPaid:
    try:
        with scope.reading(db):
            return tax.tax_paid(
                db, scope.user_id, scope.display_currency, date_from, date_to, scope.source
            )
    except BadRange:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, BAD_RANGE) from None


@router.get("/tax", response_model=TaxOut)
@view_as_allowed
def get_tax(
    scope: Spending,
    db: UserDB,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
) -> TaxOut:
    result = _tax_paid(scope, db, date_from, date_to)
    return TaxOut(
        date_from=result.date_from,
        date_to=result.date_to,
        total_aed=tax.TaxAmount(aed=result.total_aed).rounded().aed,
        groups=[
            TaxGroupOut(
                country=group.country,
                currency=group.currency,
                kinds=group.kinds,
                months=[
                    TaxMonthOut(month=m.month, **_tax_totals(m.totals, m.invoices))
                    for m in group.months
                ],
                **_tax_totals(group.totals, group.invoices),
            )
            for group in result.groups
        ],
    )


@router.get("/tax.csv", response_class=Response, responses={200: {"content": {"text/csv": {}}}})
@view_as_allowed
def get_tax_csv(
    scope: Spending,
    db: UserDB,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
) -> Response:
    result = _tax_paid(scope, db, date_from, date_to)
    name = f"tax-paid-{result.date_from.isoformat()}-to-{result.date_to.isoformat()}.csv"
    return Response(
        tax.to_csv(result),
        media_type="text/csv; charset=utf-8",
        headers={"content-disposition": f'attachment; filename="{name}"'},
    )

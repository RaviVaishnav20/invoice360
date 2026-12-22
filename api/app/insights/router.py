"""The Insights API: dining, merchants and platforms (S-23.1). Trips have their own (`/trips`).

    GET /insights/dining     dining spend, visits, average bill, tips and service charges in the
                             range, and the same per month
    GET /insights/merchants  top merchants, and spend per platform and country

Filters: `date_from` and `date_to` (default: the last 12 calendar months). How spend is counted:
`app.insights.service`.

During an admin's "view as" (S-15.2) it shows the viewed user's insights, read from the admin
spending views as `app_admin`.
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from app.admin.view_as import view_as_allowed
from app.auth.deps import Spending, UserDB
from app.insights import service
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
    id: uuid.UUID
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

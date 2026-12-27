"""The admin's exchange rates (S-12.1, architecture §6.2, §13).

    GET    /admin/fx-rates                       ECB status and the rates entered by hand
    POST   /admin/fx-rates                       enter (or replace) a rate by hand
    DELETE /admin/fx-rates/{rate_id}             remove a rate entered by hand
    GET    /admin/fx-rates/convert?on=&from=&to= the rate the app would use

Every endpoint needs an admin (403 for a user, 401 signed out). Rates are reference data, not a
user's data. Reads use the request's session (every session may read `fx_rates`); changes go
through an unscoped session, the only kind the table accepts writes from, with the audit entry in
the same transaction. ECB rows can't be changed or removed here: a rate entered by hand for the
same date wins over them.
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app.audit import record
from app.auth.deps import AdminUser, UserDB
from app.fx import rates
from app.fx.tasks import queue_recompute
from app.models import AuditAction, FxRate, FxSource
from app.registry.admin import system_session

router = APIRouter(prefix="/admin", tags=["exchange rates"], responses={401: {}, 403: {}})

RATE_NOT_FOUND = "No rate entered by hand with this ID."
MANUAL_LIMIT = 500

Currency = Annotated[str, Field(min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$")]


class ManualRateIn(BaseModel):
    currency: Currency
    rate_date: dt.date
    aed_per_unit: Decimal = Field(gt=0, max_digits=20, decimal_places=10)


class ManualRateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    currency: str
    rate_date: dt.date
    aed_per_unit: Decimal = Field(validation_alias="rate")
    updated_at: dt.datetime


class FxOverview(BaseModel):
    latest_ecb_date: dt.date | None
    ecb_currencies: list[str]  # quoted on the latest ECB day
    manual: list[ManualRateOut]  # newest first


class RateOut(BaseModel):
    from_currency: str
    to_currency: str
    on: dt.date
    rate: Decimal
    rate_date: dt.date
    source: str


def _bad_request(message: str) -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, message)


@router.get("/fx-rates", response_model=FxOverview)
def overview(admin: AdminUser, db: UserDB) -> FxOverview:
    latest = rates.latest_ecb_date(db)
    currencies: list[str] = []
    if latest is not None:
        currencies = list(
            db.scalars(
                select(FxRate.currency)
                .where(FxRate.source == FxSource.ECB.value, FxRate.rate_date == latest)
                .order_by(FxRate.currency)
            )
        )
    manual = db.scalars(
        select(FxRate)
        .where(FxRate.source == FxSource.MANUAL.value)
        .order_by(FxRate.rate_date.desc(), FxRate.currency)
        .limit(MANUAL_LIMIT)
    ).all()
    return FxOverview(
        latest_ecb_date=latest,
        ecb_currencies=currencies,
        manual=[ManualRateOut.model_validate(row) for row in manual],
    )


@router.post(
    "/fx-rates",
    response_model=ManualRateOut,
    status_code=status.HTTP_201_CREATED,
    responses={400: {}},
)
def set_manual_rate(body: ManualRateIn, admin: AdminUser) -> ManualRateOut:
    currency = body.currency.upper()
    with system_session() as db:
        previous = db.scalar(
            select(FxRate.rate).where(
                FxRate.currency == currency,
                FxRate.rate_date == body.rate_date,
                FxRate.source == FxSource.MANUAL.value,
            )
        )
        try:
            row = rates.set_manual(db, currency, body.rate_date, body.aed_per_unit)
        except ValueError as exc:
            raise _bad_request(str(exc)) from None
        record(
            db,
            admin,
            AuditAction.FX_RATE_SET,
            details={
                "currency": currency,
                "rate_date": body.rate_date.isoformat(),
                "aed_per_unit": str(row.rate),
                "previous": str(previous) if previous is not None else None,
            },
        )
        db.commit()
        saved = ManualRateOut.model_validate(row)
    queue_recompute()  # amounts that used the old rate, or had none, follow it
    return saved


@router.delete("/fx-rates/{rate_id}", status_code=status.HTTP_204_NO_CONTENT, responses={404: {}})
def delete_manual_rate(rate_id: uuid.UUID, admin: AdminUser) -> None:
    with system_session() as db:
        row = db.get(FxRate, rate_id, with_for_update=True)
        if row is None or row.source != FxSource.MANUAL.value:
            raise HTTPException(status.HTTP_404_NOT_FOUND, RATE_NOT_FOUND)
        record(
            db,
            admin,
            AuditAction.FX_RATE_DELETE,
            details={
                "currency": row.currency,
                "rate_date": row.rate_date.isoformat(),
                "aed_per_unit": str(row.rate),
            },
        )
        db.delete(row)
        db.commit()
    queue_recompute()  # amounts that used it go back to the rate before it


@router.get("/fx-rates/convert", response_model=RateOut, responses={404: {}})
def convert(
    admin: AdminUser,
    db: UserDB,
    on: Annotated[dt.date, Query()],
    from_currency: Annotated[str, Query(alias="from", pattern=r"^[A-Za-z]{3}$")],
    to_currency: Annotated[str, Query(alias="to", pattern=r"^[A-Za-z]{3}$")] = rates.AED,
) -> RateOut:
    try:
        found = rates.rate(db, on, from_currency, to_currency)
    except rates.NoRate as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from None
    return RateOut(
        from_currency=found.from_currency,
        to_currency=found.to_currency,
        on=found.on,
        rate=found.rate,
        rate_date=found.rate_date,
        source=found.source,
    )

"""The trips API (S-22.3), shown in Insights.

    GET    /trips                         the user's trips, newest first, with their total in AED
                                          and the flights / hotel / local split
    GET    /trips/for-invoice/{id}        the trip an invoice is on (or was taken out of), if any
    GET    /trips/{id}                    one trip with its items
    PATCH  /trips/{id}                    rename (an empty name puts the default back)
    POST   /trips/merge                   merge two or more trips
    POST   /trips/{id}/split              move some items to a new trip
    POST   /trips/{id}/items              put an invoice or a statement row on the trip (moved, or
                                          back after removal)
    DELETE /trips/{id}/items/{item_id}    take an item (an invoice or a statement row) out

An item is an invoice or statement-only spend (S-29.1); split and take out name it by its `id`.

During an admin's "view as" (S-15.2) the reads show the viewed user's trips from the admin spending
views; the changes are refused, as every write is during view-as.
"""

import datetime as dt
import uuid
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Response
from fastapi import status as http
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.admin.view_as import view_as_allowed
from app.admin.views import USER_TABLES
from app.auth.deps import CurrentUser, Spending, UserDB
from app.documents.screenshots import user_lock
from app.models import Invoice, Transaction, Trip
from app.overview.router import Amount
from app.overview.service import Money
from app.trips import edits, service

router = APIRouter(prefix="/trips", tags=["trips"], responses={401: {}})

TRIP_NOT_FOUND = "Trip not found."
INVOICE_NOT_FOUND = "Invoice not found."
ITEM_NOT_FOUND = "This invoice isn't on the trip."


class TripOut(BaseModel):
    id: uuid.UUID
    name: str | None  # the user's own name; None: show the destination
    destination: str | None
    destination_country: str | None
    start_date: dt.date
    end_date: dt.date
    total: Amount
    flights: Amount
    hotel: Amount
    local: Amount
    items: int
    not_converted: int  # items without an AED amount yet, left out of the total


class TripsOut(BaseModel):
    display_currency: str
    trips: list[TripOut]


class TripItemOut(BaseModel):
    id: uuid.UUID  # the invoice, or the statement row: what split and take out name
    invoice_id: uuid.UUID | None  # None: statement-only spend (S-29.1), which has no page yet
    role: str  # flight, hotel or local
    date: dt.date
    merchant: str | None
    doc_kind: str | None
    currency: str | None
    amount: Decimal | None  # as printed, in `currency`
    amount_aed: Amount | None  # None: no AED amount yet
    removed: bool  # taken out by the user: not counted


class TripDetailOut(BaseModel):
    display_currency: str
    trip: TripOut
    items: list[TripItemOut]


class TripRef(BaseModel):
    id: uuid.UUID
    name: str | None
    destination: str | None
    start_date: dt.date
    end_date: dt.date


class InvoiceTripOut(BaseModel):
    trip: TripRef | None
    removed: bool  # the invoice was taken out of `trip`


class RenameIn(BaseModel):
    name: str | None = Field(default=None, max_length=edits.NAME_MAX)


class MergeIn(BaseModel):
    trip_ids: list[uuid.UUID] = Field(min_length=2, max_length=50)


class SplitIn(BaseModel):
    item_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)  # the items' `id`


class AddItemIn(BaseModel):
    """An invoice, or a statement row (S-29.1): exactly one."""

    invoice_id: uuid.UUID | None = None
    txn_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one(self) -> "AddItemIn":
        if (self.invoice_id is None) == (self.txn_id is None):
            raise ValueError("give an invoice_id or a txn_id")
        return self


def _amount(money: Money) -> Amount:
    return Amount(aed=money.aed, display=money.display)


def _trip_out(s: service.TripSummary) -> TripOut:
    return TripOut(
        id=s.id,
        name=s.name,
        destination=s.destination,
        destination_country=s.destination_country,
        start_date=s.start_date,
        end_date=s.end_date,
        total=_amount(s.total),
        flights=_amount(s.flights),
        hotel=_amount(s.hotel),
        local=_amount(s.local),
        items=s.items,
        not_converted=s.not_converted,
    )


def _detail_out(detail: service.TripDetail, display_currency: str) -> TripDetailOut:
    return TripDetailOut(
        display_currency=display_currency,
        trip=_trip_out(detail.summary),
        items=[
            TripItemOut(
                id=i.invoice_id or i.txn_id,
                invoice_id=i.invoice_id,
                role=i.role.value,
                date=i.day,
                merchant=i.merchant,
                doc_kind=i.doc_kind,
                currency=i.currency,
                amount=i.amount,
                amount_aed=_amount(i.money) if i.money else None,
                removed=i.excluded,
            )
            for i in detail.items
        ],
    )


def _trip(db: Session, trip_id: uuid.UUID) -> Trip:
    trip = db.get(Trip, trip_id)
    if trip is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, TRIP_NOT_FOUND)
    return trip


def _detail(db: Session, user_id: uuid.UUID, trip_id: uuid.UUID, currency: str) -> TripDetailOut:
    detail = service.trip_detail(db, user_id, trip_id, currency, USER_TABLES)
    if detail is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, TRIP_NOT_FOUND)
    return _detail_out(detail, currency)


@router.get("", response_model=TripsOut)
@view_as_allowed
def list_trips(scope: Spending, db: UserDB) -> TripsOut:
    with scope.reading(db):
        trips = service.trip_list(db, scope.user_id, scope.display_currency, scope.source)
    return TripsOut(display_currency=scope.display_currency, trips=[_trip_out(t) for t in trips])


@router.get("/for-invoice/{invoice_id}", response_model=InvoiceTripOut)
@view_as_allowed
def trip_of_invoice(invoice_id: uuid.UUID, scope: Spending, db: UserDB) -> InvoiceTripOut:
    with scope.reading(db):
        found = service.trip_of_invoice(db, scope.user_id, invoice_id, scope.source)
    if found is None:
        return InvoiceTripOut(trip=None, removed=False)
    ref, removed = found
    return InvoiceTripOut(
        trip=TripRef(
            id=ref.id,
            name=ref.name,
            destination=ref.destination,
            start_date=ref.start_date,
            end_date=ref.end_date,
        ),
        removed=removed,
    )


@router.get("/{trip_id}", response_model=TripDetailOut, responses={404: {}})
@view_as_allowed
def read_trip(trip_id: uuid.UUID, scope: Spending, db: UserDB) -> TripDetailOut:
    with scope.reading(db):
        detail = service.trip_detail(
            db, scope.user_id, trip_id, scope.display_currency, scope.source
        )
    if detail is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, TRIP_NOT_FOUND)
    return _detail_out(detail, scope.display_currency)


@router.patch("/{trip_id}", response_model=TripDetailOut, responses={400: {}, 404: {}, 422: {}})
def rename_trip(trip_id: uuid.UUID, body: RenameIn, user: CurrentUser, db: UserDB) -> TripDetailOut:
    user_lock(db, user.id)
    edits.rename(_trip(db, trip_id), body.name)
    db.commit()
    return _detail(db, user.id, trip_id, user.display_currency)


@router.post("/merge", response_model=TripDetailOut, responses={400: {}, 404: {}, 422: {}})
def merge_trips(body: MergeIn, user: CurrentUser, db: UserDB) -> TripDetailOut:
    user_lock(db, user.id)
    trips = [_trip(db, trip_id) for trip_id in dict.fromkeys(body.trip_ids)]
    try:
        target = edits.merge(db, trips)
    except edits.TripEditError as exc:
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    target_id = target.id
    db.commit()
    return _detail(db, user.id, target_id, user.display_currency)


@router.post(
    "/{trip_id}/split", response_model=TripDetailOut, responses={400: {}, 404: {}, 422: {}}
)
def split_trip(trip_id: uuid.UUID, body: SplitIn, user: CurrentUser, db: UserDB) -> TripDetailOut:
    user_lock(db, user.id)
    try:
        new = edits.split(db, _trip(db, trip_id), list(dict.fromkeys(body.item_ids)))
    except edits.TripEditError as exc:
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    new_id = new.id
    db.commit()
    return _detail(db, user.id, new_id, user.display_currency)


@router.post("/{trip_id}/items", response_model=TripDetailOut, responses={404: {}})
def add_trip_item(
    trip_id: uuid.UUID, body: AddItemIn, user: CurrentUser, db: UserDB
) -> TripDetailOut:
    user_lock(db, user.id)
    trip = _trip(db, trip_id)
    if body.txn_id is not None:
        txn = db.scalar(select(Transaction).where(Transaction.id == body.txn_id))
        if txn is None:
            raise HTTPException(http.HTTP_404_NOT_FOUND, ITEM_NOT_FOUND)
        edits.add_txn_item(db, trip, txn)
        db.commit()
        return _detail(db, user.id, trip_id, user.display_currency)
    invoice = db.scalar(select(Invoice).where(Invoice.id == body.invoice_id))
    if invoice is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, INVOICE_NOT_FOUND)
    edits.add_item(db, trip, invoice)
    db.commit()
    return _detail(db, user.id, trip_id, user.display_currency)


@router.delete(
    "/{trip_id}/items/{item_id}", status_code=http.HTTP_204_NO_CONTENT, responses={404: {}}
)
def remove_trip_item(
    trip_id: uuid.UUID, item_id: uuid.UUID, user: CurrentUser, db: UserDB
) -> Response:
    user_lock(db, user.id)
    if not edits.remove_item(db, _trip(db, trip_id), item_id):
        raise HTTPException(http.HTTP_404_NOT_FOUND, ITEM_NOT_FOUND)
    db.commit()
    return Response(status_code=http.HTTP_204_NO_CONTENT)

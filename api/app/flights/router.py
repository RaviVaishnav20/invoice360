"""Travel: every flight the user has taken (S-34.20, `app.flights`).

    GET    /flights               flights, newest first, with totals, counts by year and the
                                  filter options; ?year=&person=&airline=&country=
    POST   /flights               add a flight by hand
    PATCH  /flights/{id}          change a flight; sync keeps the change from then on
    DELETE /flights/{id}          remove a flight (one read from documents stays hidden)

The user's own data only: none of these answers while an admin views as a user, and the admin has
no other way to read flights (§13).
"""

import datetime as dt
import re
import uuid
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi import status as http
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.auth.deps import CurrentUser, UserDB
from app.flights import service
from app.flights.service import Filters, FlightView, Place
from app.flights.sync import normalise_flight_number

router = APIRouter(prefix="/flights", tags=["flights"], responses={401: {}})

NOT_FOUND = "Flight not found."
NO_DATE = "Enter the date of the flight."
NO_FLIGHT = "Enter the flight number, or where it flew from and to."
_CODE = re.compile(r"^[A-Za-z]{3}$")
_COUNTRY = re.compile(r"^[A-Z]{2}$")


class PlaceOut(BaseModel):
    code: str | None
    label: str | None
    country: str | None

    @classmethod
    def of(cls, place: Place) -> "PlaceOut":
        return cls(code=place.code, label=place.label, country=place.country)


class DocumentOut(BaseModel):
    id: uuid.UUID
    filename: str | None
    doc_kind: str | None
    invoice_id: uuid.UUID | None


class FlightOut(BaseModel):
    id: uuid.UUID
    flight_date: dt.date
    departure_time: str | None
    origin: str | None
    destination: str | None
    origin_place: PlaceOut
    destination_place: PlaceOut
    airline: str | None
    flight_number: str | None
    booking_reference: str | None
    cabin: str | None
    passengers: list[str]
    people: list[str]
    amount: Decimal | None
    currency: str | None
    amount_aed: Decimal | None
    distance_km: int | None
    source: str
    user_edited: bool
    documents: list[DocumentOut]

    @classmethod
    def of(cls, view: FlightView) -> "FlightOut":
        flight = view.flight
        return cls(
            id=flight.id,
            flight_date=flight.flight_date,
            departure_time=flight.departure_time,
            origin=flight.origin,
            destination=flight.destination,
            origin_place=PlaceOut.of(view.origin),
            destination_place=PlaceOut.of(view.destination),
            airline=flight.airline,
            flight_number=flight.flight_number,
            booking_reference=flight.booking_reference,
            cabin=flight.cabin,
            passengers=list(flight.passengers or ()),
            people=view.people,
            amount=flight.amount,
            currency=flight.currency,
            amount_aed=flight.amount_aed,
            distance_km=view.distance_km,
            source=flight.source,
            user_edited=flight.user_edited,
            documents=[
                DocumentOut(
                    id=d.id, filename=d.filename, doc_kind=d.doc_kind, invoice_id=d.invoice_id
                )
                for d in view.documents
            ],
        )


class TotalsOut(BaseModel):
    flights: int
    countries: int
    airlines: int
    distance_km: int


class YearOut(BaseModel):
    year: int
    flights: int


class OptionsOut(BaseModel):
    years: list[int]
    people: list[str]
    airlines: list[str]
    countries: list[str]


class TravelOut(BaseModel):
    flights: list[FlightOut]
    totals: TotalsOut
    years: list[YearOut]
    options: OptionsOut


def _clean(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    text = " ".join(value.split())
    if len(text) > limit:
        raise ValueError(f"Keep it under {limit} characters.")
    return text or None


class FlightIn(BaseModel):
    """A flight as the user types it. On PATCH only the fields sent change."""

    model_config = ConfigDict(extra="forbid")

    flight_date: dt.date | None = None
    departure_time: str | None = Field(default=None, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    origin: str | None = None
    destination: str | None = None
    airline: str | None = None
    flight_number: str | None = None
    booking_reference: str | None = None
    cabin: str | None = None
    passengers: list[str] | None = Field(default=None, max_length=20)
    amount: Decimal | None = Field(default=None, gt=0, max_digits=14, decimal_places=2)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")

    @field_validator("origin", "destination")
    @classmethod
    def _place(cls, value: str | None) -> str | None:
        text = _clean(value, 60)
        return text.upper() if text and _CODE.match(text) else text

    @field_validator("airline")
    @classmethod
    def _airline(cls, value: str | None) -> str | None:
        return _clean(value, 100)

    @field_validator("cabin")
    @classmethod
    def _cabin(cls, value: str | None) -> str | None:
        return _clean(value, 40)

    @field_validator("booking_reference")
    @classmethod
    def _reference(cls, value: str | None) -> str | None:
        return _clean(value, 20)

    @field_validator("flight_number")
    @classmethod
    def _number(cls, value: str | None) -> str | None:
        text = _clean(value, 10)
        if text is None:
            return None
        number = normalise_flight_number(text)
        if number is None:
            raise ValueError("Enter a flight number like EK 501.")
        return number

    @field_validator("passengers")
    @classmethod
    def _passengers(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        return [n for n in (_clean(v, 100) for v in value) if n]

    @model_validator(mode="after")
    def _price(self) -> "FlightIn":
        sent = self.model_fields_set
        if ("amount" in sent) != ("currency" in sent) or (self.amount is None) != (
            self.currency is None
        ):
            raise ValueError("Enter the price and its currency together.")
        return self


def _travel(db: UserDB, user: CurrentUser, filters: Filters) -> TravelOut:
    found = service.travel(db, user.id, filters)
    return TravelOut(
        flights=[FlightOut.of(v) for v in found.flights],
        totals=TotalsOut(**vars(found.totals)),
        years=[YearOut(year=y, flights=n) for y, n in found.years],
        options=OptionsOut(
            years=found.options_years,
            people=found.options_people,
            airlines=found.options_airlines,
            countries=found.options_countries,
        ),
    )


@router.get("", response_model=TravelOut)
def get_flights(
    user: CurrentUser,
    db: UserDB,
    year: Annotated[int | None, Query(ge=1950, le=2100)] = None,
    person: Annotated[str | None, Query(max_length=100)] = None,
    airline: Annotated[str | None, Query(max_length=100)] = None,
    country: Annotated[str | None, Query(pattern=r"^[A-Za-z]{2}$")] = None,
) -> TravelOut:
    filters = Filters(
        year=year,
        person=person or None,
        airline=airline or None,
        country=country.upper() if country else None,
    )
    return _travel(db, user, filters)


@router.post("", response_model=FlightOut, status_code=http.HTTP_201_CREATED)
def post_flight(body: FlightIn, user: CurrentUser, db: UserDB) -> FlightOut:
    if body.flight_date is None:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, NO_DATE)
    if body.flight_number is None and (body.origin is None or body.destination is None):
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, NO_FLIGHT)
    values = body.model_dump()
    values["passengers"] = values["passengers"] or []
    flight = service.create(db, user.id, values)
    return FlightOut.of(service.one_view(db, user.id, flight))


@router.patch("/{flight_id}", response_model=FlightOut)
def patch_flight(flight_id: uuid.UUID, body: FlightIn, user: CurrentUser, db: UserDB) -> FlightOut:
    flight = service.get_flight(db, user.id, flight_id)
    if flight is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    changes = {name: getattr(body, name) for name in body.model_fields_set}
    if "flight_date" in changes and changes["flight_date"] is None:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, NO_DATE)
    if "passengers" in changes:
        changes["passengers"] = changes["passengers"] or []
    flight = service.update(db, flight, changes)
    return FlightOut.of(service.one_view(db, user.id, flight))


@router.delete("/{flight_id}", status_code=http.HTTP_204_NO_CONTENT)
def delete_flight(flight_id: uuid.UUID, user: CurrentUser, db: UserDB) -> Response:
    flight = service.get_flight(db, user.id, flight_id)
    if flight is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    service.remove(db, flight)
    return Response(status_code=http.HTTP_204_NO_CONTENT)

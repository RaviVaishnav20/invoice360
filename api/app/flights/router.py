"""Travel: every flight the user has taken, and every train, bus and cab journey (S-34.20,
S-34.35, `app.flights`).

    GET    /flights               journeys, newest first, with totals (counts, spend in AED and
                                  each traveller's share), counts by year and the filter
                                  options; ?year=&person=&airline=&country=&mode=. With
                                  `person`, each journey has that traveller's share of its price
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
from app.flights.service import Filters, FlightView, Place, Totals
from app.flights.sync import NUMBER_MAX, normalise_flight_number
from app.models import Mode

router = APIRouter(prefix="/flights", tags=["flights"], responses={401: {}})

NOT_FOUND = "Flight not found."
NO_DATE = "Enter the date of the flight."
NO_FLIGHT = "Enter the flight number, or where it flew from and to."
NO_ROUTE = "Enter where it went from and to."
BAD_NUMBER = "Enter a flight number like EK 501."
_CODE = re.compile(r"^[A-Za-z]{3}$")
_COUNTRY = re.compile(r"^[A-Z]{2}$")


class PlaceOut(BaseModel):
    code: str | None
    label: str | None
    country: str | None
    lat: float | None  # for the map (S-34.37); null when the place isn't known
    lon: float | None

    @classmethod
    def of(cls, place: Place) -> "PlaceOut":
        return cls(
            code=place.code,
            label=place.label,
            country=place.country,
            lat=place.lat,
            lon=place.lon,
        )


class DocumentOut(BaseModel):
    id: uuid.UUID
    filename: str | None
    doc_kind: str | None
    invoice_id: uuid.UUID | None


class FlightOut(BaseModel):
    id: uuid.UUID
    mode: Mode
    city: str | None  # a cab ride's, as printed
    city_place: PlaceOut | None  # a cab ride's city and country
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
    # The filtered traveller's share of the price (S-34.36); null with no `person` filter.
    share_amount: Decimal | None
    share_aed: Decimal | None
    distance_km: int | None
    source: str
    user_edited: bool
    documents: list[DocumentOut]

    @classmethod
    def of(cls, view: FlightView) -> "FlightOut":
        flight = view.flight
        return cls(
            id=flight.id,
            mode=Mode(flight.mode),
            city=flight.city,
            city_place=PlaceOut.of(view.city) if view.city else None,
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
            share_amount=view.share_amount,
            share_aed=view.share_aed,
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


class PersonSpendOut(BaseModel):
    name: str | None  # null: journeys with no traveller named
    journeys: int
    spend_aed: Decimal


class TotalsOut(BaseModel):
    flights: int
    countries: int
    airlines: int
    distance_km: int
    by_mode: dict[Mode, int]
    spend_aed: Decimal  # the filtered traveller's share, with a `person` filter
    priced: int  # journeys with a price in AED
    by_person: list[PersonSpendOut]

    @classmethod
    def of(cls, totals: Totals) -> "TotalsOut":
        return cls(
            flights=totals.flights,
            countries=totals.countries,
            airlines=totals.airlines,
            distance_km=totals.distance_km,
            by_mode={Mode(mode): count for mode, count in totals.by_mode.items()},
            spend_aed=totals.spend_aed,
            priced=totals.priced,
            by_person=[
                PersonSpendOut(name=p.name, journeys=p.journeys, spend_aed=p.spend_aed)
                for p in totals.by_person
            ],
        )


class YearOut(BaseModel):
    year: int
    flights: int


class OptionsOut(BaseModel):
    years: list[int]
    people: list[str]
    airlines: list[str]
    countries: list[str]
    modes: list[Mode]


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

    mode: Mode | None = None  # a flight when not sent on POST
    city: str | None = None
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

    @field_validator("city")
    @classmethod
    def _city(cls, value: str | None) -> str | None:
        return _clean(value, 60)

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
        """Kept as typed here: only a flight's is read as a flight number (`journey_number`)."""
        return _clean(value, NUMBER_MAX)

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


def journey_number(mode: str, number: str | None) -> str | None:
    """A flight's number read as one (`EK 501` → `EK501`); a train's as typed."""
    if number is None or mode != Mode.FLIGHT.value:
        return number
    flight_number = normalise_flight_number(number)
    if flight_number is None:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, BAD_NUMBER)
    return flight_number


def _check_route(
    mode: str,
    flight_number: str | None,
    origin: str | None,
    destination: str | None,
) -> None:
    """A flight needs its number or its route, a train or bus its route. A cab ride needs
    neither: a receipt often prints only the fare."""
    routed = origin is not None and destination is not None
    if mode == Mode.FLIGHT.value and flight_number is None and not routed:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, NO_FLIGHT)
    if mode in (Mode.TRAIN.value, Mode.BUS.value) and not routed:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, NO_ROUTE)


def _travel(db: UserDB, user: CurrentUser, filters: Filters) -> TravelOut:
    found = service.travel(db, user.id, filters)
    return TravelOut(
        flights=[FlightOut.of(v) for v in found.flights],
        totals=TotalsOut.of(found.totals),
        years=[YearOut(year=y, flights=n) for y, n in found.years],
        options=OptionsOut(
            years=found.options_years,
            people=found.options_people,
            airlines=found.options_airlines,
            countries=found.options_countries,
            modes=[Mode(m) for m in found.options_modes],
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
    mode: Mode | None = None,
) -> TravelOut:
    filters = Filters(
        year=year,
        person=person or None,
        airline=airline or None,
        country=country.upper() if country else None,
        mode=mode.value if mode else None,
    )
    return _travel(db, user, filters)


@router.post("", response_model=FlightOut, status_code=http.HTTP_201_CREATED)
def post_flight(body: FlightIn, user: CurrentUser, db: UserDB) -> FlightOut:
    if body.flight_date is None:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, NO_DATE)
    mode = (body.mode or Mode.FLIGHT).value
    number = journey_number(mode, body.flight_number)
    _check_route(mode, number, body.origin, body.destination)
    values = {**body.model_dump(), "mode": mode, "flight_number": number}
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
    if changes.get("mode") is None:
        changes.pop("mode", None)
    else:
        changes["mode"] = changes["mode"].value
    mode = changes.get("mode", flight.mode)
    if "flight_number" in changes or "mode" in changes:
        changes["flight_number"] = journey_number(
            mode, changes.get("flight_number", flight.flight_number)
        )
    merged = {
        name: changes.get(name, getattr(flight, name))
        for name in ("flight_number", "origin", "destination")
    }
    _check_route(mode, **merged)
    flight = service.update(db, flight, changes)
    return FlightOut.of(service.one_view(db, user.id, flight))


@router.delete("/{flight_id}", status_code=http.HTTP_204_NO_CONTENT)
def delete_flight(flight_id: uuid.UUID, user: CurrentUser, db: UserDB) -> Response:
    flight = service.get_flight(db, user.id, flight_id)
    if flight is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    service.remove(db, flight)
    return Response(status_code=http.HTTP_204_NO_CONTENT)

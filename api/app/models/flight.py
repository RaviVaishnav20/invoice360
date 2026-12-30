"""Journeys the user has taken: flights, and trains, buses and cabs (S-34.20, S-34.35,
architecture §11).

`flights` (per user, row-level security): one row per flight segment, whoever booked it and
whether or not it was paid through an invoice in the app. Filled by `app.flights.sync` from
`flight_ticket` invoices and from `travel_record` documents (boarding passes, itineraries,
booking confirmations with no price), or added by the user. From S-34.35 the same table holds
every leg of a train or bus booking and every cab ride, told apart by `mode`.

- `mode`: `flight`, `train`, `bus` or `cab`. For a train, `flight_number` is the train number as
  printed and `cabin` its class (3A); for a train, bus or cab, `airline` is who ran it (IRCTC, the
  bus operator, Uber) and `origin` and `destination` the station code or place as printed (a
  cab's pickup and drop-off). City, country and distance then come from `app.trips.places`.
- `city`: the city a cab ride was in, as printed. Null for the other modes.

- `flight_number` is normalised (`EK 001` → `EK1`); `origin` and `destination` are the IATA code
  when printed, else the place as printed. City, country and distance come from
  `app.trips.airports` on read.
- `passengers`: every name printed for this segment, from all of its documents.
- `amount`, `currency`, `fx_rate`, `amount_aed`: the segment's share of the ticket's price (the
  priced invoice, `invoice_id`); null when no document gave a price. Never spend: the ticket's
  invoice is what counts in totals.
- `match_key`: the flight and day sync read it as (`2024-03-12|EK1`, or `2024-03-12|DXB>BOM`
  without a flight number). A user's edit never changes it, so sync still finds the row.
- `source`: `auto` (sync made it) or `user` (added by hand). `user_edited`: the user changed it, so
  sync never changes its details or deletes it, but still links new documents of the same flight.
  `excluded`: an auto row the user removed; sync keeps it so it never comes back.
- `flight_documents` links a flight to every document it was read from, so a flight opens its
  documents and the same flight from two documents stays one row.

The admin never sees flights: no `admin_spending_*` view and no grant to `app_admin` (§13).
"""

import datetime as dt
import enum
import uuid
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.invoice import FX_RATE, MONEY, _created_at, _user_fk, _uuid_pk


class FlightSource(enum.StrEnum):
    AUTO = "auto"  # read from documents
    USER = "user"  # added by hand


class Mode(enum.StrEnum):
    FLIGHT = "flight"
    TRAIN = "train"
    BUS = "bus"
    CAB = "cab"


class Flight(Base):
    __tablename__ = "flights"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_flights_id_user_id"),
        CheckConstraint("source IN ('auto', 'user')", name="source"),
        CheckConstraint("mode IN ('flight', 'train', 'bus', 'cab')", name="mode"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency"),
        CheckConstraint("departure_time ~ '^[0-2][0-9]:[0-5][0-9]$'", name="departure_time"),
        ForeignKeyConstraint(
            ["invoice_id", "user_id"],
            ["invoices.id", "invoices.user_id"],
            name="fk_flights_invoice_id_invoices",
            ondelete="SET NULL (invoice_id)",
        ),
        Index("ix_flights_user_id_flight_date", "user_id", "flight_date"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    mode: Mapped[str] = mapped_column(
        String(8), default=Mode.FLIGHT.value, server_default=Mode.FLIGHT.value
    )
    city: Mapped[str | None] = mapped_column(String(60))
    flight_date: Mapped[dt.date] = mapped_column(Date)
    departure_time: Mapped[str | None] = mapped_column(String(5))
    origin: Mapped[str | None] = mapped_column(String(60))
    destination: Mapped[str | None] = mapped_column(String(60))
    airline: Mapped[str | None] = mapped_column(String(100))
    flight_number: Mapped[str | None] = mapped_column(String(10))
    booking_reference: Mapped[str | None] = mapped_column(String(20))
    cabin: Mapped[str | None] = mapped_column(String(40))
    passengers: Mapped[list[str]] = mapped_column(
        ARRAY(String(100)), default=list, server_default=text("'{}'")
    )
    amount: Mapped[Decimal | None] = mapped_column(MONEY)
    currency: Mapped[str | None] = mapped_column(String(3))
    fx_rate: Mapped[Decimal | None] = mapped_column(FX_RATE)
    amount_aed: Mapped[Decimal | None] = mapped_column(MONEY)
    invoice_id: Mapped[uuid.UUID | None] = mapped_column()
    match_key: Mapped[str] = mapped_column(String(160))
    source: Mapped[str] = mapped_column(String(8), default=FlightSource.AUTO.value)
    user_edited: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    excluded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class FlightDocument(Base):
    __tablename__ = "flight_documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["flight_id", "user_id"],
            ["flights.id", "flights.user_id"],
            name="fk_flight_documents_flight_id_flights",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["document_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_flight_documents_document_id_documents",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "flight_id", "document_id", name="uq_flight_documents_flight_id_document_id"
        ),
        Index("ix_flight_documents_document_id", "document_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    flight_id: Mapped[uuid.UUID] = mapped_column()
    document_id: Mapped[uuid.UUID] = mapped_column()
    user_id: Mapped[uuid.UUID] = _user_fk()
    created_at: Mapped[dt.datetime] = _created_at()

"""Trips and the invoices in them (S-22.3, architecture §11).

A trip is a stretch of days away: flights and hotels set its dates and destination, and local spend
inside those days joins it (`app.trips.grouping`). Its total is worked out on read from its items
(`app.trips.service`), so nothing here holds an amount.

- `trips.name` is the user's own name; null means the default (the destination). `user_edited` is
  set once the user merges or splits it: grouping then keeps its dates and never removes items from
  it, and only adds new spend inside its dates.
- `trip_items` links an invoice, or statement-only spend (a transaction, `txn_id`, S-29.1), to a
  trip, with its part of the split (`role`: flight, hotel or local). Each item holds exactly one
  of the two, and each is in at most one trip. `source = user` rows (added, split or merged by the
  user) are never moved by grouping, and `excluded` rows are items the user took out: grouping
  never adds them back.

Both tables are user-owned, with row-level security.
"""

import datetime as dt
import enum
import uuid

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
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.invoice import _created_at, _user_fk, _uuid_pk


class TripRole(enum.StrEnum):
    FLIGHT = "flight"  # flights, trains, buses, car rentals and packages: getting there
    HOTEL = "hotel"
    LOCAL = "local"  # rides, dining and other spend at the destination


class TripItemSource(enum.StrEnum):
    AUTO = "auto"  # grouping put it there
    USER = "user"  # the user added, split or merged it


def _in(column: str, values: type[enum.StrEnum]) -> str:
    listed = ", ".join(f"'{v.value}'" for v in values)
    return f"{column} IN ({listed})"


class Trip(Base):
    __tablename__ = "trips"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_trips_id_user_id"),
        CheckConstraint("end_date >= start_date", name="dates"),
        CheckConstraint("destination_country ~ '^[A-Z]{2}$'", name="destination_country"),
        Index("ix_trips_user_id_start_date", "user_id", "start_date"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    name: Mapped[str | None] = mapped_column(String(200))
    destination: Mapped[str | None] = mapped_column(String(100))
    destination_country: Mapped[str | None] = mapped_column(String(2))
    start_date: Mapped[dt.date] = mapped_column(Date)
    end_date: Mapped[dt.date] = mapped_column(Date)
    user_edited: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TripItem(Base):
    __tablename__ = "trip_items"
    __table_args__ = (
        UniqueConstraint("user_id", "invoice_id", name="uq_trip_items_user_id_invoice_id"),
        UniqueConstraint("user_id", "txn_id", name="uq_trip_items_user_id_txn_id"),
        ForeignKeyConstraint(
            ["trip_id", "user_id"],
            ["trips.id", "trips.user_id"],
            name="fk_trip_items_trip_id_trips",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["invoice_id", "user_id"],
            ["invoices.id", "invoices.user_id"],
            name="fk_trip_items_invoice_id_invoices",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["txn_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name="fk_trip_items_txn_id_transactions",
            ondelete="CASCADE",
        ),
        CheckConstraint("(invoice_id IS NULL) <> (txn_id IS NULL)", name="invoice_or_txn"),
        CheckConstraint(_in("role", TripRole), name="role"),
        CheckConstraint(_in("source", TripItemSource), name="source"),
        Index("ix_trip_items_trip_id", "trip_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    trip_id: Mapped[uuid.UUID] = mapped_column()
    invoice_id: Mapped[uuid.UUID | None] = mapped_column()
    txn_id: Mapped[uuid.UUID | None] = mapped_column()  # statement-only spend (S-29.1)
    role: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(16), default=TripItemSource.AUTO.value)
    excluded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[dt.datetime] = _created_at()

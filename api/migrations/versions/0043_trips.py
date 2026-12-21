"""Trips (S-22.3, architecture §11, §13).

- `trips` (per user, row-level security): name (null: the destination), destination and its
  country, start and end dates, and `user_edited` (merged or split by the user).
- `trip_items` (per user, row-level security): an invoice in a trip, its part of the split (flight,
  hotel or local), who put it there (auto or user) and whether the user took it out. An invoice is
  in at most one trip.
- `admin_spending_trips` and `admin_spending_trip_items`: what an admin's "view as" may see of
  trips (the admin may see trips, §13). Items the user took out are left out.

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.config import APP_ADMIN_ROLE
from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ADMIN_TRIPS = """
    SELECT t.id, t.user_id, t.name, t.destination, t.destination_country,
           t.start_date, t.end_date
    FROM trips t
"""
_ADMIN_TRIP_ITEMS = """
    SELECT i.id, i.user_id, i.trip_id, i.invoice_id, i.role
    FROM trip_items i
    WHERE NOT i.excluded
"""


def upgrade() -> None:
    op.create_table(
        "trips",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(200), nullable=True),
        sa.Column("destination", sa.String(100), nullable=True),
        sa.Column("destination_country", sa.String(2), nullable=True),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("user_edited", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("end_date >= start_date", name=op.f("ck_trips_dates")),
        sa.CheckConstraint(
            "destination_country ~ '^[A-Z]{2}$'", name=op.f("ck_trips_destination_country")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_trips_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trips")),
        sa.UniqueConstraint("id", "user_id", name="uq_trips_id_user_id"),
    )
    op.create_index("ix_trips_user_id_start_date", "trips", ["user_id", "start_date"])
    grant_app_user("trips")
    enable_user_rls("trips")

    op.create_table(
        "trip_items",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("excluded", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("role IN ('flight', 'hotel', 'local')", name=op.f("ck_trip_items_role")),
        sa.CheckConstraint("source IN ('auto', 'user')", name=op.f("ck_trip_items_source")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_trip_items_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["trip_id", "user_id"],
            ["trips.id", "trips.user_id"],
            name="fk_trip_items_trip_id_trips",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id", "user_id"],
            ["invoices.id", "invoices.user_id"],
            name="fk_trip_items_invoice_id_invoices",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trip_items")),
        sa.UniqueConstraint("user_id", "invoice_id", name="uq_trip_items_user_id_invoice_id"),
    )
    op.create_index("ix_trip_items_trip_id", "trip_items", ["trip_id"])
    grant_app_user("trip_items")
    enable_user_rls("trip_items")

    op.execute(f"CREATE VIEW admin_spending_trips AS {_ADMIN_TRIPS}")
    op.execute(f"GRANT SELECT ON admin_spending_trips TO {APP_ADMIN_ROLE}")
    op.execute(f"CREATE VIEW admin_spending_trip_items AS {_ADMIN_TRIP_ITEMS}")
    op.execute(f"GRANT SELECT ON admin_spending_trip_items TO {APP_ADMIN_ROLE}")


def downgrade() -> None:
    op.execute("DROP VIEW admin_spending_trip_items")
    op.execute("DROP VIEW admin_spending_trips")
    disable_user_rls("trip_items")
    revoke_app_user("trip_items")
    op.drop_table("trip_items")
    disable_user_rls("trips")
    revoke_app_user("trips")
    op.drop_table("trips")

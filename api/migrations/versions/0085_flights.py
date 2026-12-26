"""Flights (S-34.20, architecture §11, §16).

- `flights` (per user, row-level security): one row per flight segment the user took, read from
  flight tickets, boarding passes, itineraries and airline emails, or added by hand.
- `flight_documents` (per user, row-level security): the documents each flight was read from.

No `admin_spending_*` view and no grant to `app_admin`: the admin never sees flights (§13).

Revision ID: 0085
Revises: 0084
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0085"
down_revision: str | None = "0084"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FLIGHTS = "flights"
LINKS = "flight_documents"


def upgrade() -> None:
    op.create_table(
        FLIGHTS,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("flight_date", sa.Date(), nullable=False),
        sa.Column("departure_time", sa.String(5), nullable=True),
        sa.Column("origin", sa.String(60), nullable=True),
        sa.Column("destination", sa.String(60), nullable=True),
        sa.Column("airline", sa.String(100), nullable=True),
        sa.Column("flight_number", sa.String(10), nullable=True),
        sa.Column("booking_reference", sa.String(20), nullable=True),
        sa.Column("cabin", sa.String(40), nullable=True),
        sa.Column(
            "passengers",
            postgresql.ARRAY(sa.String(100)),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("amount", sa.Numeric(14, 2), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("fx_rate", sa.Numeric(24, 12), nullable=True),
        sa.Column("amount_aed", sa.Numeric(14, 2), nullable=True),
        sa.Column("invoice_id", sa.Uuid(), nullable=True),
        sa.Column("match_key", sa.String(160), nullable=False),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("user_edited", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("excluded", sa.Boolean(), server_default="false", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("source IN ('auto', 'user')", name=op.f("ck_flights_source")),
        sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name=op.f("ck_flights_currency")),
        sa.CheckConstraint(
            "departure_time ~ '^[0-2][0-9]:[0-5][0-9]$'", name=op.f("ck_flights_departure_time")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_flights_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["invoice_id", "user_id"],
            ["invoices.id", "invoices.user_id"],
            name="fk_flights_invoice_id_invoices",
            ondelete="SET NULL (invoice_id)",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_flights")),
        sa.UniqueConstraint("id", "user_id", name="uq_flights_id_user_id"),
    )
    op.create_index("ix_flights_user_id_flight_date", FLIGHTS, ["user_id", "flight_date"])
    grant_app_user(FLIGHTS)
    enable_user_rls(FLIGHTS)

    op.create_table(
        LINKS,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("flight_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_flight_documents_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["flight_id", "user_id"],
            ["flights.id", "flights.user_id"],
            name="fk_flight_documents_flight_id_flights",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["document_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_flight_documents_document_id_documents",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_flight_documents")),
        sa.UniqueConstraint(
            "flight_id", "document_id", name="uq_flight_documents_flight_id_document_id"
        ),
    )
    op.create_index("ix_flight_documents_document_id", LINKS, ["document_id"])
    grant_app_user(LINKS)
    enable_user_rls(LINKS)


def downgrade() -> None:
    disable_user_rls(LINKS)
    revoke_app_user(LINKS)
    op.drop_table(LINKS)
    disable_user_rls(FLIGHTS)
    revoke_app_user(FLIGHTS)
    op.drop_table(FLIGHTS)

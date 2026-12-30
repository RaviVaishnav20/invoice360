"""Trains, buses and cabs on Travel (S-34.35, architecture §11).

`flights` holds every journey from now on, told apart by `mode`:

- `mode`: `flight`, `train`, `bus` or `cab`. Every row there is today is a flight.
- `city`: the city a cab ride was in, as printed.

No new table, so row-level security and the grants of 0085 stand, and the admin still sees none
of it (§13).

Revision ID: 0090
Revises: 0089
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0090"
down_revision: str | None = "0089"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FLIGHTS = "flights"
MODE_CHECK = "ck_flights_mode"


def upgrade() -> None:
    op.add_column(FLIGHTS, sa.Column("mode", sa.String(8), server_default="flight", nullable=False))
    op.add_column(FLIGHTS, sa.Column("city", sa.String(60), nullable=True))
    op.create_check_constraint(
        op.f(MODE_CHECK), FLIGHTS, "mode IN ('flight', 'train', 'bus', 'cab')"
    )


def downgrade() -> None:
    op.execute("DELETE FROM flights WHERE mode <> 'flight'")  # they were never flights
    op.drop_constraint(op.f(MODE_CHECK), FLIGHTS, type_="check")
    op.drop_column(FLIGHTS, "city")
    op.drop_column(FLIGHTS, "mode")

"""Booking references on invoices, to match documents of one booking (S-22.2).

`invoices.booking_refs` holds every booking reference and PNR the invoice prints (travel category
fields `booking_reference`, `supplier_references` and each segment's `pnr`), written the way
`app.documents.merging.normalise_ref` writes them (`ABC-12D` → `abc12d`). Two invoices sharing one
are documents of the same booking (`app.documents.bookings`). A GIN index serves the overlap
(`&&`) query.

Existing invoices are filled from `booking_reference`, the only reference travel v1 read. Not
shown to the admin: the admin views are left as they are.

Revision ID: 0042
Revises: 0041
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "invoices",
        sa.Column(
            "booking_refs",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_invoices_booking_refs", "invoices", ["booking_refs"], postgresql_using="gin"
    )
    op.execute(
        """
        UPDATE invoices
        SET booking_refs = ARRAY[ref]
        FROM (
            SELECT id,
                   regexp_replace(
                       lower(extras -> 'category_fields' ->> 'booking_reference'),
                       '[^0-9a-z]+', '', 'g'
                   ) AS ref
            FROM invoices
        ) AS r
        WHERE r.id = invoices.id AND r.ref <> ''
        """
    )


def downgrade() -> None:
    op.drop_index("ix_invoices_booking_refs", table_name="invoices")
    op.drop_column("invoices", "booking_refs")

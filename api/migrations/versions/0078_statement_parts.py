"""Several statements in one document (S-34.7, architecture §9.3).

A yearly PDF can be twelve monthly statements joined together. Each is saved as a statement of its
own, numbered by `statements.part_no` in page order (1 for every statement saved before), so the
unique key moves from `document_id` to (`document_id`, `part_no`).

Downgrading keeps only part 1 of each document (the other parts and their transactions go).

The table already has row-level security; no new grants.

Revision ID: 0078
Revises: 0077
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0078"
down_revision: str | None = "0077"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "statements",
        sa.Column("part_no", sa.SmallInteger(), nullable=False, server_default="1"),
    )
    op.create_check_constraint(op.f("ck_statements_part_no"), "statements", "part_no >= 1")
    op.drop_constraint("uq_statements_document_id", "statements", type_="unique")
    op.create_unique_constraint(
        "uq_statements_document_id_part_no", "statements", ["document_id", "part_no"]
    )


def downgrade() -> None:
    op.execute("DELETE FROM statements WHERE part_no > 1")
    op.drop_constraint("uq_statements_document_id_part_no", "statements", type_="unique")
    op.create_unique_constraint("uq_statements_document_id", "statements", ["document_id"])
    op.drop_constraint(op.f("ck_statements_part_no"), "statements", type_="check")
    op.drop_column("statements", "part_no")

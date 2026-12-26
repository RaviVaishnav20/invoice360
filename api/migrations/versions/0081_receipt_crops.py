"""Crop several receipts in one photo or on one page into parts (S-34.12, architecture §4.1).

- `documents.split_box`: on a part cropped from a page, its box on that page
  (`{left, top, right, bottom}` in thousandths of the page's width and height, and the rotated
  `corners` when the paper's outline was found). A crop holds one page, and is never split again.
- `documents.receipt_boxes`: the boxes proposed for "Mark the receipts", while a document with
  several receipts waits for the user to mark them.
- A part cut by page (S-34.11) may now be `split` itself: its page held several receipts, which
  were cropped. The same pages still make one such part only; crops are told apart by their box
  (their id comes from it).

The table already has row-level security; no new grants. The admin views don't read the columns.

Revision ID: 0081
Revises: 0080
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0081"
down_revision: str | None = "0080"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "uq_documents_split_from_first_page"
_CHECK = "ck_documents_split_pages"

_OLD_CHECK = (
    "(split_from IS NULL AND split_first_page IS NULL AND split_last_page IS NULL)"
    " OR (split_from IS NOT NULL AND split_first_page >= 1"
    " AND split_last_page >= split_first_page AND status <> 'split')"
)
_NEW_CHECK = (
    "(split_from IS NULL AND split_first_page IS NULL AND split_last_page IS NULL"
    " AND split_box IS NULL)"
    " OR (split_from IS NOT NULL AND split_first_page >= 1"
    " AND split_last_page >= split_first_page"
    " AND (split_box IS NULL"
    " OR (split_last_page = split_first_page AND status <> 'split')))"
)


def upgrade() -> None:
    op.add_column(
        "documents", sa.Column("split_box", postgresql.JSONB(astext_type=sa.Text()), nullable=True)
    )
    op.add_column(
        "documents",
        sa.Column("receipt_boxes", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.drop_constraint(op.f(_CHECK), "documents", type_="check")
    op.create_check_constraint(op.f(_CHECK), "documents", _NEW_CHECK)
    op.drop_index(_INDEX, table_name="documents")
    op.create_index(
        _INDEX,
        "documents",
        ["split_from", "split_first_page"],
        unique=True,
        postgresql_where=sa.text("split_from IS NOT NULL AND split_box IS NULL"),
    )


def downgrade() -> None:
    # Crops go with the columns that tell them apart; a page part that was cropped becomes a
    # document to review again, never counted twice with its crops.
    op.execute("DELETE FROM documents WHERE split_box IS NOT NULL")
    op.execute(
        "UPDATE documents SET status = 'needs_review', "
        "rejection_reason = 'Several receipts here. Mark each one to read it on its own' "
        "WHERE status = 'split' AND NOT EXISTS "
        "(SELECT 1 FROM documents p WHERE p.split_from = documents.id)"
    )
    op.drop_index(_INDEX, table_name="documents")
    op.create_index(
        _INDEX,
        "documents",
        ["split_from", "split_first_page"],
        unique=True,
        postgresql_where=sa.text("split_from IS NOT NULL"),
    )
    op.drop_constraint(op.f(_CHECK), "documents", type_="check")
    op.create_check_constraint(op.f(_CHECK), "documents", _OLD_CHECK)
    op.drop_column("documents", "receipt_boxes")
    op.drop_column("documents", "split_box")

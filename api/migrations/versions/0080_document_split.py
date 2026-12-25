"""Split a document holding several invoices on separate pages (S-34.11, architecture §4.1, §4.2).

- The document status `split`: an upload whose pages hold several bills, cut into one document per
  bill. It is never counted; its parts are.
- `documents.split_from`: on a part, the document it was cut from (same user, deleted with it).
- `documents.split_first_page`, `documents.split_last_page`: the pages of the original the part
  holds. A part is never split again, and the same pages make one part only, so running the split
  again never adds parts.

The table already has row-level security; no new grants. The admin views don't read the columns.

Revision ID: 0080
Revises: 0079
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0080"
down_revision: str | None = "0079"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# As 0075 left them.
_STATUSES = (
    "'queued', 'preprocessing', 'quality', 'triage', 'extracting', 'validating', 'processed', "
    "'needs_review', 'not_a_bill', 'unclear_image', 'duplicate', 'password_needed', 'failed', "
    "'merged', 'paused'"
)


def _status_check(extra: str = "") -> None:
    op.drop_constraint(op.f("ck_documents_status"), "documents", type_="check")
    op.create_check_constraint(
        op.f("ck_documents_status"), "documents", f"status IN ({_STATUSES}{extra})"
    )


def upgrade() -> None:
    _status_check(", 'split'")
    op.add_column("documents", sa.Column("split_from", sa.Uuid(), nullable=True))
    op.add_column("documents", sa.Column("split_first_page", sa.Integer(), nullable=True))
    op.add_column("documents", sa.Column("split_last_page", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_documents_split_from_documents",
        "documents",
        "documents",
        ["split_from", "user_id"],
        ["id", "user_id"],
        ondelete="CASCADE",
    )
    op.create_check_constraint(
        op.f("ck_documents_split_pages"),
        "documents",
        "(split_from IS NULL AND split_first_page IS NULL AND split_last_page IS NULL)"
        " OR (split_from IS NOT NULL AND split_first_page >= 1"
        " AND split_last_page >= split_first_page AND status <> 'split')",
    )
    op.create_index(
        "uq_documents_split_from_first_page",
        "documents",
        ["split_from", "split_first_page"],
        unique=True,
        postgresql_where=sa.text("split_from IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_documents_split_from_first_page", table_name="documents")
    op.drop_constraint(op.f("ck_documents_split_pages"), "documents", type_="check")
    op.drop_constraint("fk_documents_split_from_documents", "documents", type_="foreignkey")
    # The parts are documents of their own once the columns go; the original is left as a
    # document to review, never counted twice with its parts.
    op.execute(
        "UPDATE documents SET status = 'needs_review', "
        "rejection_reason = 'Split into parts; review or delete it' WHERE status = 'split'"
    )
    op.drop_column("documents", "split_last_page")
    op.drop_column("documents", "split_first_page")
    op.drop_column("documents", "split_from")
    _status_check()

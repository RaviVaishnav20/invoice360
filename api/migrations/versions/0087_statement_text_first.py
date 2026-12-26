"""Read digital statements from their text, image only as backup (S-34.24, architecture §9.3).

- `document_pages.markdown`: a digital PDF page as markdown, made at preprocessing (text in
  reading order, tables with their column headers). Document content: never logged.
- `statement_page_reads.read_from`: how a kept page answer was read: `text`, `image`, or
  `text_then_image` (the text read didn't add up, so the page was read again from its image).

Both tables already have row-level security; no new grants. The admin views don't read them.

Revision ID: 0087
Revises: 0086
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0087"
down_revision: str | None = "0086"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECK = "ck_statement_page_reads_read_from"


def upgrade() -> None:
    op.add_column("document_pages", sa.Column("markdown", sa.Text(), nullable=True))
    op.add_column("statement_page_reads", sa.Column("read_from", sa.String(16), nullable=True))
    op.create_check_constraint(
        op.f(_CHECK),
        "statement_page_reads",
        "read_from IN ('text', 'image', 'text_then_image')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f(_CHECK), "statement_page_reads", type_="check")
    op.drop_column("statement_page_reads", "read_from")
    op.drop_column("document_pages", "markdown")

"""document_pages.source_key: the uploaded file a page was made from (S-5.2, §4.1).

Preprocessing replaces a document's pages with processed images, and later splits PDFs (S-5.3) and
tall screenshots (S-5.4) into several pages. Each page keeps the key of the file it came from, so
running the stage again always starts from the files as uploaded. Existing pages point at their
uploaded file, so they are backfilled from `file_key`.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("document_pages", sa.Column("source_key", sa.String(length=500), nullable=True))
    op.execute("UPDATE document_pages SET source_key = file_key")
    op.alter_column("document_pages", "source_key", nullable=False)


def downgrade() -> None:
    op.drop_column("document_pages", "source_key")

"""document_pages.text and pdf_kind: a PDF page's text layer and whether it has one (S-5.3, §4.1).

Preprocessing renders each PDF page to an image and keeps the page's built-in text, which later
stages send to the AI next to the image. `pdf_kind` is `digital` when the page has enough text to
rely on and `scanned` when it is only a picture; both are NULL for image documents.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("document_pages", sa.Column("text", sa.Text(), nullable=True))
    op.add_column("document_pages", sa.Column("pdf_kind", sa.String(length=16), nullable=True))
    op.create_check_constraint("pdf_kind", "document_pages", "pdf_kind IN ('digital', 'scanned')")


def downgrade() -> None:
    op.drop_constraint("pdf_kind", "document_pages", type_="check")
    op.drop_column("document_pages", "pdf_kind")
    op.drop_column("document_pages", "text")

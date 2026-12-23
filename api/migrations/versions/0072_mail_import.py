"""Turning processed Gmail emails into documents (S-32.1, architecture §8.4, §16).

- `documents.mail_message_id` and `mail_part`: the email a document was imported from and which
  part of it (the attachment's index, or -1 for the email rendered to a PDF). Unique per user,
  email and part, so an email is imported once. Unlinked (SET NULL) when the email row goes, as
  when the account is disconnected and its documents kept.
- `documents.source_email`: sender, subject and date of that email, kept on the document.
- `batches.mail_session_id` and `mail_page`: one batch per page of a Gmail review.
- `mail_messages.import_status` (`queued`, `done`, `failed`), `imported_at` and `import_error`.

All on tables that already have row-level security; no new grants.

Revision ID: 0072
Revises: 0071
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0072"
down_revision: str | None = "0071"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("mail_messages", sa.Column("import_status", sa.String(16), nullable=True))
    op.add_column(
        "mail_messages", sa.Column("imported_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("mail_messages", sa.Column("import_error", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_mail_messages_import_status"),
        "mail_messages",
        "import_status IS NULL OR import_status IN ('queued', 'done', 'failed')",
    )

    op.add_column("documents", sa.Column("mail_message_id", sa.Uuid(), nullable=True))
    op.add_column("documents", sa.Column("mail_part", sa.SmallInteger(), nullable=True))
    op.add_column(
        "documents",
        sa.Column("source_email", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    # `mail_messages` has no (id, user_id) key yet: the composite foreign key needs one.
    op.create_unique_constraint("uq_mail_messages_id_user_id", "mail_messages", ["id", "user_id"])
    op.create_foreign_key(
        "fk_documents_mail_message_id_mail_messages",
        "documents",
        "mail_messages",
        ["mail_message_id", "user_id"],
        ["id", "user_id"],
        ondelete="SET NULL (mail_message_id)",
    )
    op.create_index(
        "uq_documents_user_id_mail_message_id_mail_part",
        "documents",
        ["user_id", "mail_message_id", "mail_part"],
        unique=True,
        postgresql_where=sa.text("mail_message_id IS NOT NULL"),
    )

    op.add_column("batches", sa.Column("mail_session_id", sa.Uuid(), nullable=True))
    op.add_column("batches", sa.Column("mail_page", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_batches_mail_session_id_mail_review_sessions",
        "batches",
        "mail_review_sessions",
        ["mail_session_id", "user_id"],
        ["id", "user_id"],
        ondelete="SET NULL (mail_session_id)",
    )
    op.create_index(
        "uq_batches_user_id_mail_session_id_mail_page",
        "batches",
        ["user_id", "mail_session_id", "mail_page"],
        unique=True,
        postgresql_where=sa.text("mail_session_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_batches_user_id_mail_session_id_mail_page", table_name="batches")
    op.drop_constraint(
        "fk_batches_mail_session_id_mail_review_sessions", "batches", type_="foreignkey"
    )
    op.drop_column("batches", "mail_page")
    op.drop_column("batches", "mail_session_id")
    op.drop_index("uq_documents_user_id_mail_message_id_mail_part", table_name="documents")
    op.drop_constraint(
        "fk_documents_mail_message_id_mail_messages", "documents", type_="foreignkey"
    )
    op.drop_constraint("uq_mail_messages_id_user_id", "mail_messages", type_="unique")
    op.drop_column("documents", "source_email")
    op.drop_column("documents", "mail_part")
    op.drop_column("documents", "mail_message_id")
    op.drop_constraint(op.f("ck_mail_messages_import_status"), "mail_messages", type_="check")
    op.drop_column("mail_messages", "import_error")
    op.drop_column("mail_messages", "imported_at")
    op.drop_column("mail_messages", "import_status")

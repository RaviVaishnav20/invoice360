"""Merging pages of one invoice uploaded as separate files (S-17.3, §7).

- `documents.seq`: the order documents were stored in. Every document of one upload has the same
  `created_at` (the transaction's time), so a batch is ordered by `seq` to keep the order of the
  files, as in a ZIP.
- `documents.merged_into` and the status `merged`: a document whose pages were added to the one
  before it in its batch. It points at that document, and is deleted with it.
- `merge_suggestions`: pairs of neighbouring documents in a batch that may be one invoice, and
  what became of them (suggested, merged, dismissed, split). A dismissed or split pair is never
  suggested or merged again. User data, with row-level security.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATUSES = (
    "'queued', 'preprocessing', 'quality', 'triage', 'extracting', 'validating', 'processed', "
    "'needs_review', 'not_a_bill', 'unclear_image', 'duplicate', 'password_needed', 'failed'"
)


def _status_check(extra: str = "") -> None:
    op.drop_constraint(op.f("ck_documents_status"), "documents", type_="check")
    op.create_check_constraint(
        op.f("ck_documents_status"), "documents", f"status IN ({_STATUSES}{extra})"
    )


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=False), nullable=False),
    )
    op.create_index("ix_documents_batch_id_seq", "documents", ["batch_id", "seq"])
    op.add_column("documents", sa.Column("merged_into", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_documents_merged_into_documents",
        "documents",
        "documents",
        ["merged_into", "user_id"],
        ["id", "user_id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_documents_merged_into", "documents", ["merged_into"])
    _status_check(", 'merged'")
    op.create_check_constraint(
        op.f("ck_documents_merged_into_only_for_merged"),
        "documents",
        "(status = 'merged') = (merged_into IS NOT NULL)",
    )

    op.create_table(
        "merge_suggestions",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("first_id", sa.Uuid(), nullable=False),
        sa.Column("second_id", sa.Uuid(), nullable=False),
        sa.Column("signal", sa.String(length=16), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "signal IN ('strong', 'weak')", name=op.f("ck_merge_suggestions_signal")
        ),
        sa.CheckConstraint(
            "state IN ('suggested', 'merged', 'dismissed', 'split')",
            name=op.f("ck_merge_suggestions_state"),
        ),
        sa.CheckConstraint("first_id <> second_id", name=op.f("ck_merge_suggestions_two")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_merge_suggestions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["batch_id", "user_id"],
            ["batches.id", "batches.user_id"],
            name="fk_merge_suggestions_batch_id_batches",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["first_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_merge_suggestions_first_id_documents",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["second_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_merge_suggestions_second_id_documents",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_merge_suggestions")),
        sa.UniqueConstraint(
            "first_id", "second_id", name="uq_merge_suggestions_first_id_second_id"
        ),
    )
    op.create_index("ix_merge_suggestions_batch_id", "merge_suggestions", ["batch_id"])
    op.create_index("ix_merge_suggestions_second_id", "merge_suggestions", ["second_id"])
    grant_app_user("merge_suggestions")
    enable_user_rls("merge_suggestions")


def downgrade() -> None:
    disable_user_rls("merge_suggestions")
    revoke_app_user("merge_suggestions")
    op.drop_table("merge_suggestions")
    # Merged documents can't stay merged without the column: they become their own again.
    op.execute(
        "UPDATE documents SET status = 'needs_review', merged_into = NULL WHERE status = 'merged'"
    )
    op.drop_constraint(op.f("ck_documents_merged_into_only_for_merged"), "documents", type_="check")
    _status_check()
    op.drop_index("ix_documents_merged_into", table_name="documents")
    op.drop_constraint("fk_documents_merged_into_documents", "documents", type_="foreignkey")
    op.drop_column("documents", "merged_into")
    op.drop_index("ix_documents_batch_id_seq", table_name="documents")
    op.drop_column("documents", "seq")

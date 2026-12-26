"""Statement pages already read, and the provider's error code on AI calls (S-34.23).

- `statement_page_reads` (per user, row-level security): one statement page's answer from the AI,
  per page and request (`request_hash`, which covers the prompt version, schema and page image),
  kept until the statement is saved. A stage put back on the queue, or "Try again", then reads only
  the pages that failed. No `admin_spending_*` view and no grant to `app_admin`.
- `llm_calls.error_code`: the provider's own code for a failed call (e.g. `content_filter`,
  `invalid_prompt`). `admin_spending_ai_costs` gains it and `http_status`: the code only, never the
  error's message or the content filter categories, which stay in `llm_calls.error`.

Revision ID: 0082
Revises: 0081
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.config import APP_ADMIN_ROLE
from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0082"
down_revision: str | None = "0081"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# As 0075 left it.
_OLD_AI_COSTS = """
    SELECT c.id, c.user_id, c.document_id, c.created_at, c.stage, c.provider, c.model, c.status,
           c.is_fallback, c.input_tokens, c.output_tokens, c.cost_usd, c.cost_aed
    FROM llm_calls c
"""

_AI_COSTS = """
    SELECT c.id, c.user_id, c.document_id, c.created_at, c.stage, c.provider, c.model, c.status,
           c.is_fallback, c.input_tokens, c.output_tokens, c.cost_usd, c.cost_aed,
           c.http_status, c.error_code
    FROM llm_calls c
"""


def _ai_costs_view(select: str) -> None:
    op.execute("DROP VIEW admin_spending_ai_costs")
    op.execute(f"CREATE VIEW admin_spending_ai_costs AS {select}")
    op.execute(f"GRANT SELECT ON admin_spending_ai_costs TO {APP_ADMIN_ROLE}")


def upgrade() -> None:
    op.add_column("llm_calls", sa.Column("error_code", sa.String(64), nullable=True))
    _ai_costs_view(_AI_COSTS)

    op.create_table(
        "statement_page_reads",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("page_no", sa.SmallInteger(), nullable=False),
        sa.Column("prompt_version", sa.String(64), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("answer", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("repaired", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("page_no >= 1", name=op.f("ck_statement_page_reads_page_no")),
        sa.ForeignKeyConstraint(
            ["document_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_statement_page_reads_document_id_documents",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_statement_page_reads_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_statement_page_reads")),
        sa.UniqueConstraint(
            "document_id",
            "page_no",
            "request_hash",
            name="uq_statement_page_reads_document_id_page_no_request_hash",
        ),
    )
    grant_app_user("statement_page_reads")
    enable_user_rls("statement_page_reads")


def downgrade() -> None:
    disable_user_rls("statement_page_reads")
    revoke_app_user("statement_page_reads")
    op.drop_table("statement_page_reads")
    _ai_costs_view(_OLD_AI_COSTS)
    op.drop_column("llm_calls", "error_code")

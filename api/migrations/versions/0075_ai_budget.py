"""AI cost view and per-user budget (S-33.2, architecture §13, §14).

- `users.ai_budget_aed`: an optional monthly AI budget in AED (NULL: no cap). Once a user's AI
  cost this month reaches it, bulk and Gmail work pauses (`app.budget`).
- `users.ai_budget_notified_month`: the first day of the last month the user and the admins were
  told the budget was reached, so it is said once a month.
- The document status `paused` and `documents.paused_stage`: a bulk or Gmail document held before
  an AI stage (`triage` or `extract`) because its user's budget was reached. It goes on from that
  stage when the user is under budget again.
- `admin_spending_ai_costs`: one row per AI call, for the admin's cost page. Ids, names, counts and
  costs only (no prompt, output, error text or document content), and system calls (no user) too.
  Readable only by `app_admin`; like every admin view it runs as its owner, so row-level security
  on `llm_calls` doesn't hide other users' rows.

Revision ID: 0075
Revises: 0074
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.config import APP_ADMIN_ROLE

revision: str = "0075"
down_revision: str | None = "0074"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# As 0030 left them.
_STATUSES = (
    "'queued', 'preprocessing', 'quality', 'triage', 'extracting', 'validating', 'processed', "
    "'needs_review', 'not_a_bill', 'unclear_image', 'duplicate', 'password_needed', 'failed', "
    "'merged'"
)

_AI_COSTS = """
    SELECT c.id, c.user_id, c.document_id, c.created_at, c.stage, c.provider, c.model, c.status,
           c.is_fallback, c.input_tokens, c.output_tokens, c.cost_usd, c.cost_aed
    FROM llm_calls c
"""


def _status_check(extra: str = "") -> None:
    op.drop_constraint(op.f("ck_documents_status"), "documents", type_="check")
    op.create_check_constraint(
        op.f("ck_documents_status"), "documents", f"status IN ({_STATUSES}{extra})"
    )


def upgrade() -> None:
    op.add_column("users", sa.Column("ai_budget_aed", sa.Numeric(14, 2), nullable=True))
    op.add_column("users", sa.Column("ai_budget_notified_month", sa.Date(), nullable=True))
    op.create_check_constraint(op.f("ck_users_ai_budget_aed"), "users", "ai_budget_aed > 0")

    op.add_column("documents", sa.Column("paused_stage", sa.String(32), nullable=True))
    _status_check(", 'paused'")
    op.create_check_constraint(
        op.f("ck_documents_paused_stage"),
        "documents",
        "(status = 'paused') = (paused_stage IS NOT NULL)"
        " AND (paused_stage IS NULL OR paused_stage IN ('triage', 'extract'))",
    )

    op.execute(f"CREATE VIEW admin_spending_ai_costs AS {_AI_COSTS}")
    op.execute(f"GRANT SELECT ON admin_spending_ai_costs TO {APP_ADMIN_ROLE}")


def downgrade() -> None:
    op.execute("DROP VIEW admin_spending_ai_costs")
    op.drop_constraint(op.f("ck_documents_paused_stage"), "documents", type_="check")
    # A paused document goes back to the status it was paused from; its stage runs again on the
    # next retry.
    op.execute(
        "UPDATE documents SET status = CASE paused_stage WHEN 'triage' THEN 'quality' "
        "ELSE 'triage' END WHERE status = 'paused'"
    )
    _status_check()
    op.drop_column("documents", "paused_stage")
    op.drop_constraint(op.f("ck_users_ai_budget_aed"), "users", type_="check")
    op.drop_column("users", "ai_budget_notified_month")
    op.drop_column("users", "ai_budget_aed")

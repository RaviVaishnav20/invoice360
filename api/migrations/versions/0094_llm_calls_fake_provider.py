"""`llm_calls.provider` may be `fake` (S-36.11, REVIEW.md M19, architecture §15).

The `make e2e` stack answers every AI call with the fake provider (`LLM_FAKE`, `app.llm.fake`);
its calls are logged like any other, as provider `fake`. Downgrading deletes those rows.

Revision ID: 0094
Revises: 0093
Create Date: 2027-01-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0094"
down_revision: str | None = "0093"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _provider_check(values: Sequence[str]) -> None:
    op.drop_constraint(op.f("ck_llm_calls_provider"), "llm_calls", type_="check")
    op.create_check_constraint(
        op.f("ck_llm_calls_provider"),
        "llm_calls",
        "provider IN (" + ", ".join(f"'{v}'" for v in values) + ")",
    )


def upgrade() -> None:
    _provider_check(("claude", "gpt", "fake"))


def downgrade() -> None:
    op.execute("DELETE FROM llm_calls WHERE provider = 'fake'")
    _provider_check(("claude", "gpt"))

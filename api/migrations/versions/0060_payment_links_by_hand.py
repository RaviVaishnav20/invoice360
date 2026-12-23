"""Links the user makes, accepts or rejects (S-28.2, architecture §10.4, §16).

`payment_links.status` gains two values:

- `user`: linked by hand, or a suggestion the user accepted. The engine never touches it.
- `rejected`: a suggestion the user rejected, or a link they unlinked. Kept so the engine never
  offers that pair again; it allocates nothing.

Revision ID: 0060
Revises: 0059
Create Date: 2026-12-23
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0060"
down_revision: str | None = "0059"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "payment_links"
CHECK = "ck_payment_links_status"
NAME = "status"  # the naming convention makes it ck_payment_links_status


def upgrade() -> None:
    op.drop_constraint(op.f(CHECK), TABLE, type_="check")
    op.create_check_constraint(NAME, TABLE, "status IN ('auto', 'suggested', 'user', 'rejected')")


def downgrade() -> None:
    op.execute("DELETE FROM payment_links WHERE status IN ('user', 'rejected')")
    op.drop_constraint(op.f(CHECK), TABLE, type_="check")
    op.create_check_constraint(NAME, TABLE, "status IN ('auto', 'suggested')")

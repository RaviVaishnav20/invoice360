"""Gmail review decisions, sender rules and the page in view (S-31.5, architecture §8.3, §13).

- `mail_messages.decided_by`: `user`, or `sender_rule` for an email an "Always skip" rule skipped
  (so undoing the rule brings back only those). `decision` may only be `processed` or `skipped`.
- `mail_review_sessions.current_page`: the page the user is looking at. `page_no` (pages loaded)
  can be one ahead of it, loaded in the background. Existing searches show their newest page.
- `mail_review_sessions.failed_label_pages`: the pages whose AI quick read failed (`label_status`
  is only the newest page's).
- `sender_rules` (per user, row-level security): a sender address, lower case, the user always
  processes or always skips. No `admin_spending_*` view and no grant to `app_admin`.

Revision ID: 0071
Revises: 0070
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0071"
down_revision: str | None = "0070"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("mail_messages", sa.Column("decided_by", sa.String(16), nullable=True))
    op.create_check_constraint(
        op.f("ck_mail_messages_decision"),
        "mail_messages",
        "decision IS NULL OR decision IN ('processed', 'skipped')",
    )
    op.create_check_constraint(
        op.f("ck_mail_messages_decided_by"),
        "mail_messages",
        "decided_by IS NULL OR decided_by IN ('user', 'sender_rule')",
    )

    op.add_column(
        "mail_review_sessions",
        sa.Column("current_page", sa.Integer(), server_default=sa.text("1"), nullable=False),
    )
    op.execute("UPDATE mail_review_sessions SET current_page = GREATEST(page_no, 1)")
    op.add_column(
        "mail_review_sessions",
        sa.Column(
            "failed_label_pages",
            postgresql.ARRAY(sa.Integer()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    op.execute(
        "UPDATE mail_review_sessions SET failed_label_pages = ARRAY[page_no]"
        " WHERE label_status = 'failed'"
    )
    op.create_check_constraint(
        op.f("ck_mail_review_sessions_current_page"), "mail_review_sessions", "current_page >= 1"
    )

    op.create_table(
        "sender_rules",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("sender", sa.String(320), nullable=False),
        sa.Column("rule", sa.String(16), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "rule IN ('always_process', 'always_skip')", name=op.f("ck_sender_rules_rule")
        ),
        sa.CheckConstraint("sender = lower(sender)", name=op.f("ck_sender_rules_sender_lower")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_sender_rules_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sender_rules")),
        sa.UniqueConstraint("user_id", "sender", name="uq_sender_rules_user_id_sender"),
    )
    grant_app_user("sender_rules")
    enable_user_rls("sender_rules")


def downgrade() -> None:
    disable_user_rls("sender_rules")
    revoke_app_user("sender_rules")
    op.drop_table("sender_rules")
    op.drop_constraint(
        op.f("ck_mail_review_sessions_current_page"), "mail_review_sessions", type_="check"
    )
    op.drop_column("mail_review_sessions", "failed_label_pages")
    op.drop_column("mail_review_sessions", "current_page")
    op.drop_constraint(op.f("ck_mail_messages_decided_by"), "mail_messages", type_="check")
    op.drop_constraint(op.f("ck_mail_messages_decision"), "mail_messages", type_="check")
    op.drop_column("mail_messages", "decided_by")

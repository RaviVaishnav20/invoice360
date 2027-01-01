"""Trusted senders and private data (S-36.7, REVIEW.md M12, M13, M14, architecture §8.3, §15).

- `mail_messages.sender_verified`: Gmail's own `Authentication-Results` header showed DMARC pass
  for the From domain. An always-process sender rule applies only then. Emails saved before are
  not verified, so an undecided one waits for review.
- `invoice_type_versions.few_shots` is dropped: nothing read it, and it kept extractions of users'
  documents in a global table. The frozen-columns trigger is replaced without it.
- `merchant_aliases` becomes per user (`id` key, `user_id` with row-level security, one row per
  user and text): transfer descriptions name
  the people a user pays. The global rows can't be given to a user, so they are deleted; each
  user's texts are asked about again when next read. No grant to `app_admin` (§13).
- `type_proposals.status` may be `approval`: a generated type whose samples all came from one user
  waits for an admin to switch it on.

Revision ID: 0093
Revises: 0092
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from app.rls import disable_user_rls, enable_system_write_only, enable_user_rls

revision: str = "0093"
down_revision: str | None = "0092"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ALIASES = "merchant_aliases"
STATUSES = ("collecting", "generating", "testing", "active", "failed")

# The columns a saved version may never change (0052), less `few_shots`.
_FROZEN = (
    "type_id",
    "version",
    "prompt",
    "schema_ext",
    "detection_hints",
    "model_pref",
    "source",
    "source_sha256",
)


def _frozen(columns: Sequence[str]) -> None:
    changed = " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in columns)
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION invoice_type_versions_frozen() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF {changed} THEN
                RAISE EXCEPTION 'a saved type version never changes: add a new version'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )


def _statuses(values: Sequence[str]) -> None:
    op.drop_constraint(op.f("ck_type_proposals_status"), "type_proposals", type_="check")
    op.create_check_constraint(
        op.f("ck_type_proposals_status"),
        "type_proposals",
        "status IN (" + ", ".join(f"'{v}'" for v in values) + ")",
    )


def upgrade() -> None:
    op.add_column(
        "mail_messages",
        sa.Column("sender_verified", sa.Boolean(), server_default=sa.false(), nullable=False),
    )

    _frozen(_FROZEN)
    op.drop_column("invoice_type_versions", "few_shots")

    disable_user_rls(ALIASES)
    op.execute("DELETE FROM merchant_aliases")
    op.drop_constraint(op.f("pk_merchant_aliases"), ALIASES, type_="primary")
    op.add_column(ALIASES, sa.Column("user_id", sa.Uuid(), nullable=False))
    op.create_foreign_key(
        op.f("fk_merchant_aliases_user_id_users"),
        ALIASES,
        "users",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.add_column(
        ALIASES,
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
    )
    op.create_primary_key(op.f("pk_merchant_aliases"), ALIASES, ["id"])
    op.create_unique_constraint(
        "uq_merchant_aliases_user_id_pattern", ALIASES, ["user_id", "pattern"]
    )
    enable_user_rls(ALIASES)

    _statuses((*STATUSES[:3], "approval", *STATUSES[3:]))


def downgrade() -> None:
    op.execute("UPDATE type_proposals SET status = 'collecting' WHERE status = 'approval'")
    _statuses(STATUSES)

    disable_user_rls(ALIASES)
    op.execute("DELETE FROM merchant_aliases")
    op.drop_constraint("uq_merchant_aliases_user_id_pattern", ALIASES, type_="unique")
    op.drop_constraint(op.f("pk_merchant_aliases"), ALIASES, type_="primary")
    op.drop_column(ALIASES, "id")
    op.drop_constraint(op.f("fk_merchant_aliases_user_id_users"), ALIASES, type_="foreignkey")
    op.drop_column(ALIASES, "user_id")
    op.create_primary_key(op.f("pk_merchant_aliases"), ALIASES, ["pattern"])
    enable_system_write_only(ALIASES)

    op.add_column(
        "invoice_type_versions",
        sa.Column(
            "few_shots",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
    )
    _frozen((*_FROZEN[:5], "few_shots", *_FROZEN[5:]))

    op.drop_column("mail_messages", "sender_verified")

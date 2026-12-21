"""upload_tokens, with row-level security, and `upload_token_owner(hash)` (S-16.4, §7, §16).

A request from the iOS Shortcut carries a token and no session, so it has no user to scope to, and
row-level security shows it no tokens. `upload_token_owner(hash)` is a SECURITY DEFINER function
owned by app_owner (which bypasses row-level security) and executable only by app_user. Given the
SHA-256 of a token it returns the owner's id and nothing else; an unknown or revoked (deleted)
token gives NULL. The API then reads the token row in the owner's own session.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.config import APP_USER_ROLE
from app.rls import disable_user_rls, enable_user_rls, grant_app_user, revoke_app_user

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OWNER = "upload_token_owner(text)"


def upgrade() -> None:
    op.create_table(
        "upload_tokens",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("label", sa.String(length=100), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_upload_tokens_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_upload_tokens")),
    )
    op.create_index("ix_upload_tokens_token_hash", "upload_tokens", ["token_hash"], unique=True)
    op.create_index("ix_upload_tokens_user_id", "upload_tokens", ["user_id"], unique=False)
    grant_app_user("upload_tokens")
    enable_user_rls("upload_tokens")
    op.execute(
        """
        CREATE FUNCTION upload_token_owner(hash text)
        RETURNS uuid
        LANGUAGE sql STABLE SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$
            SELECT t.user_id FROM upload_tokens t WHERE t.token_hash = hash
        $$
        """
    )
    op.execute(f"REVOKE ALL ON FUNCTION {_OWNER} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_OWNER} TO {APP_USER_ROLE}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION IF EXISTS {_OWNER}")
    disable_user_rls("upload_tokens")
    revoke_app_user("upload_tokens")
    op.drop_index("ix_upload_tokens_user_id", table_name="upload_tokens")
    op.drop_index("ix_upload_tokens_token_hash", table_name="upload_tokens")
    op.drop_table("upload_tokens")

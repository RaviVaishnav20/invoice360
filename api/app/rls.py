"""Migration helpers for table access and row-level security (S-2.4, architecture §13).

A user-owned table is opened to the API, and limited to the request's user, in its migration:

    op.create_table("things", sa.Column("user_id", ...), ...)
    grant_app_user("things")
    enable_user_rls("things")

and closed again in `downgrade()` with `disable_user_rls` and `revoke_app_user` before the table is
dropped. Global tables (shared by everyone, like `users`) get only `grant_app_user`.

Migrations call these functions, so change them only in ways that keep the result of existing
migrations the same; add a new function for new behaviour.

Row-level security is enabled but not forced. Table owners bypass it, so `app_owner` (migrations,
and later the admin spending views) sees every row. `app_user` sees only rows whose `user_id`
equals `app.user_id`. When `app.user_id` is unset or empty, it sees no rows and can't insert any.
`app_user` is never granted TRUNCATE, which ignores row-level security.

A table that also holds system rows (`user_id` NULL, written by work done for no user, such as
`llm_calls` for type generation) uses `enable_user_rls_with_system_rows` instead: a session
scoped to a user still sees and writes only that user's rows, and an unscoped session sees and
writes only the system rows.
"""

from alembic import op

from app.config import APP_USER_ROLE
from app.db import USER_ID_SETTING

# NULLIF + missing_ok: an unset setting gives NULL (and so no rows), not an error. After a
# transaction that set it, a pooled connection reports '' rather than unset.
CURRENT_USER_ID = f"NULLIF(current_setting('{USER_ID_SETTING}', true), '')::uuid"
_OWN_ROW = f"user_id = {CURRENT_USER_ID}"

# One policy per command: the rows a command may see (USING) and may write (WITH CHECK).
_POLICIES: dict[str, str] = {
    "select": f"FOR SELECT USING ({_OWN_ROW})",
    "insert": f"FOR INSERT WITH CHECK ({_OWN_ROW})",
    "update": f"FOR UPDATE USING ({_OWN_ROW}) WITH CHECK ({_OWN_ROW})",
    "delete": f"FOR DELETE USING ({_OWN_ROW})",
}


# The same four commands for tables with system rows: NULL matches NULL (an unscoped session).
_OWN_OR_SYSTEM_ROW = f"user_id IS NOT DISTINCT FROM {CURRENT_USER_ID}"
_POLICIES_WITH_SYSTEM_ROWS: dict[str, str] = {
    command: rule.replace(_OWN_ROW, _OWN_OR_SYSTEM_ROW) for command, rule in _POLICIES.items()
}


def _quote(table: str) -> str:
    if not table.isidentifier() or table.lower() != table:
        raise ValueError(f"unexpected table name: {table!r}")
    return f'"{table}"'


def grant_app_user(table: str) -> None:
    """Let the API (`app_user`) select, insert, update and delete rows of `table`."""
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_quote(table)} TO {APP_USER_ROLE}")


def revoke_app_user(table: str) -> None:
    op.execute(f"REVOKE ALL ON {_quote(table)} FROM {APP_USER_ROLE}")


def enable_user_rls(table: str) -> None:
    """Turn on row-level security for `table`, which must have a `user_id uuid` column: each
    command sees and writes only the rows of the user in `app.user_id`."""
    name = _quote(table)
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    for command, rule in _POLICIES.items():
        op.execute(f'CREATE POLICY "{table}_{command}" ON {name} {rule}')


def enable_user_rls_with_system_rows(table: str) -> None:
    """Like `enable_user_rls`, for a table whose `user_id` may be NULL: a scoped session sees and
    writes only its user's rows, an unscoped one only the rows with no user. Undo it with
    `disable_user_rls` (the policy names are the same)."""
    name = _quote(table)
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    for command, rule in _POLICIES_WITH_SYSTEM_ROWS.items():
        op.execute(f'CREATE POLICY "{table}_{command}" ON {name} {rule}')


def disable_user_rls(table: str) -> None:
    name = _quote(table)
    for command in _POLICIES:
        op.execute(f'DROP POLICY IF EXISTS "{table}_{command}" ON {name}')
    op.execute(f"ALTER TABLE {name} DISABLE ROW LEVEL SECURITY")


# Global tables written only by the system (an unscoped session) and read by everyone.
_NO_USER = f"{CURRENT_USER_ID} IS NULL"
_SYSTEM_WRITE_POLICIES: dict[str, str] = {
    "select": "FOR SELECT USING (true)",
    "insert": f"FOR INSERT WITH CHECK ({_NO_USER})",
    "update": f"FOR UPDATE USING ({_NO_USER}) WITH CHECK ({_NO_USER})",
    "delete": f"FOR DELETE USING ({_NO_USER})",
}


def enable_system_write_only(table: str) -> None:
    """For a global table (no `user_id`) that only the system and the admin change (S-10.1): every
    session reads every row, but only an unscoped session (`app.user_id` unset: the worker, the
    seeder, admin endpoints that open a system session) may insert, update or delete. A request
    scoped to a user can't change it, whatever the API does. Undo it with `disable_user_rls`."""
    name = _quote(table)
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    for command, rule in _SYSTEM_WRITE_POLICIES.items():
        op.execute(f'CREATE POLICY "{table}_{command}" ON {name} {rule}')

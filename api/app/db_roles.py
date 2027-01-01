"""Postgres roles and database ownership (S-2.4, architecture §13).

`python -m app.db_roles` connects as the superuser (POSTGRES_USER, POSTGRES_PASSWORD) to the server
named in DATABASE_OWNER_URL and makes sure that:

- `app_owner` (can log in) exists. It owns the database and every table and runs migrations. Table
  owners bypass row-level security, so it never serves requests.
- `app_user` (can log in) exists. It serves requests, and row-level security applies to it. Each
  migration grants it access table by table (`app.rls.grant_app_user`), so a new table or view is
  closed to it until a migration opens it.
- `app_admin` (can't log in) exists. Migrations grant it SELECT on the `admin_spending_*` views
  only (S-15.1). `app_user` may switch to it (`SET LOCAL ROLE app_admin`, `app.admin.spending`) but
  doesn't inherit its grants, so a user's request can't read those views without switching.
- None of them is a superuser, and none can bypass row-level security, create roles or create
  databases.
- The `app_owner` and `app_user` passwords are the ones in DATABASE_OWNER_URL and DATABASE_URL.
  They are hashed (SCRAM-SHA-256) before they are sent, so the server and its logs never see them.
- The database, and every table, view and sequence in `public`, belong to `app_owner`. Databases
  migrated before S-2.4 were owned by the superuser.

Safe to run again. The api container runs it at start, before migrations.
"""

import sys

import psycopg
from psycopg import sql
from sqlalchemy.engine import URL

from app.config import (
    APP_ADMIN_ROLE,
    APP_OWNER_ROLE,
    APP_USER_ROLE,
    Settings,
    SettingsError,
    get_settings,
    parse_database_url,
)

# Arbitrary key for an advisory lock taken in the `postgres` database, so concurrent runs (api start
# and a test session) change roles one at a time.
_LOCK_KEY = 1360_2004
_ROLE_LIMITS = "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
_MAINTENANCE_DB = "postgres"

# relkind → the ALTER keyword for objects whose owner is moved to app_owner.
_KINDS = {
    "r": "TABLE",
    "p": "TABLE",
    "f": "FOREIGN TABLE",
    "v": "VIEW",
    "m": "MATERIALIZED VIEW",
    "S": "SEQUENCE",
}


def superuser_url(settings: Settings, database: str | None = None) -> URL:
    """URL for POSTGRES_USER on DATABASE_OWNER_URL's server; its database unless one is given."""
    owner = parse_database_url(settings.secret("database_owner_url"))
    return owner.set(
        username=settings.postgres_user,
        password=settings.secret("postgres_password").get_secret_value(),
        database=database or owner.database,
    )


def connect(url: URL) -> psycopg.Connection[tuple[object, ...]]:
    """A psycopg connection (autocommit) from a SQLAlchemy URL."""
    conninfo = url.set(drivername="postgresql").render_as_string(hide_password=False)
    return psycopg.connect(conninfo, autocommit=True, connect_timeout=10)


def ensure_roles(conn: psycopg.Connection[tuple[object, ...]], passwords: dict[str, str]) -> None:
    """Create or update the three roles, and let app_user switch to app_admin. `passwords` maps
    the login roles to their password."""
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_KEY,))
        for role in (APP_OWNER_ROLE, APP_USER_ROLE, APP_ADMIN_ROLE):
            exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
            login: sql.Composable
            if role in passwords:
                verifier = conn.pgconn.encrypt_password(
                    passwords[role].encode(), role.encode(), b"scram-sha-256"
                )
                login = sql.SQL("LOGIN PASSWORD {}").format(sql.Literal(verifier.decode()))
            else:
                login = sql.SQL("NOLOGIN PASSWORD NULL")
            conn.execute(
                sql.SQL("{verb} ROLE {role} WITH {limits} {login}").format(
                    verb=sql.SQL("ALTER" if exists else "CREATE"),
                    role=sql.Identifier(role),
                    limits=sql.SQL(_ROLE_LIMITS),
                    login=login,
                )
            )
        # INHERIT FALSE: app_user gets none of app_admin's grants unless it switches role.
        conn.execute(
            sql.SQL("GRANT {admin} TO {user} WITH INHERIT FALSE, SET TRUE").format(
                admin=sql.Identifier(APP_ADMIN_ROLE), user=sql.Identifier(APP_USER_ROLE)
            )
        )


def ensure_ownership(conn: psycopg.Connection[tuple[object, ...]], database: str) -> int:
    """Make app_owner own the database and everything in `public`. Returns how many objects moved.
    `conn` must be connected to `database`."""
    owner = sql.Identifier(APP_OWNER_ROLE)
    with conn.transaction():
        conn.execute(
            sql.SQL("ALTER DATABASE {} OWNER TO {}").format(sql.Identifier(database), owner)
        )
        rows = conn.execute(
            """
            SELECT c.relkind, c.relname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relkind IN ('r', 'p', 'f', 'v', 'm', 'S')
              AND pg_get_userbyid(c.relowner) <> %s
              -- A sequence that belongs to a table column moves with its table.
              AND NOT (c.relkind = 'S' AND EXISTS (
                  SELECT 1 FROM pg_depend d
                  WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                    AND d.deptype IN ('a', 'i')))
            ORDER BY c.relname
            """,
            (APP_OWNER_ROLE,),
        ).fetchall()
        for kind, name in rows:
            conn.execute(
                sql.SQL("ALTER {} {} OWNER TO {}").format(
                    sql.SQL(_KINDS[str(kind)]), sql.Identifier("public", str(name)), owner
                )
            )
    return len(rows)


def setup(settings: Settings, database: str | None = None) -> int:
    """Roles, then ownership of `database` (DATABASE_OWNER_URL's by default). Returns how many
    objects were handed to app_owner."""
    owner_url = parse_database_url(settings.secret("database_owner_url"))
    user_url = parse_database_url(settings.secret("database_url"))
    # Both passwords are present: Settings checks it.
    passwords = {APP_OWNER_ROLE: str(owner_url.password), APP_USER_ROLE: str(user_url.password)}
    database = database or str(owner_url.database)
    with connect(superuser_url(settings, _MAINTENANCE_DB)) as conn:
        ensure_roles(conn, passwords)
    with connect(superuser_url(settings, database)) as conn:
        return ensure_ownership(conn, database)


def main() -> int:
    try:
        moved = setup(get_settings())
    except SettingsError as exc:
        print(f"Configuration error.\n{exc}", file=sys.stderr)
        return 1
    except psycopg.Error as exc:
        # Postgres messages name roles and objects, never passwords.
        print(f"Database role setup failed: {exc}", file=sys.stderr)
        return 1
    roles = ", ".join((APP_OWNER_ROLE, APP_USER_ROLE, APP_ADMIN_ROLE))
    suffix = f"; {moved} object(s) handed to {APP_OWNER_ROLE}" if moved else ""
    print(f"Database roles ready ({roles}){suffix}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

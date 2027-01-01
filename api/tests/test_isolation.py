"""The isolation framework itself (S-2.4): roles, request scope, and RLS on every user table."""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.auth.deps import UserDB
from app.auth.sessions import SessionStore
from app.config import APP_ADMIN_ROLE, APP_OWNER_ROLE, APP_USER_ROLE, get_settings
from app.db import get_engine, get_sessionmaker, scope_to_user, scoped_user_id, user_session
from app.db_roles import setup as setup_roles
from app.db_roles import superuser_url
from app.redis_client import get_redis
from tests.helpers import make_user

CURRENT_USER_ID = text("SELECT NULLIF(current_setting('app.user_id', true), '')")
COMMANDS = {"SELECT", "INSERT", "UPDATE", "DELETE"}


# --- Roles ---


def test_roles_have_only_what_they_need(owner_engine: Engine) -> None:
    with owner_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolcanlogin "
                "FROM pg_roles WHERE rolname = ANY(:names)"
            ),
            {"names": [APP_OWNER_ROLE, APP_USER_ROLE, APP_ADMIN_ROLE]},
        ).all()
    roles = {r.rolname: r for r in rows}
    assert set(roles) == {APP_OWNER_ROLE, APP_USER_ROLE, APP_ADMIN_ROLE}
    for r in roles.values():
        assert not (r.rolsuper or r.rolbypassrls or r.rolcreaterole or r.rolcreatedb), r.rolname
    assert roles[APP_OWNER_ROLE].rolcanlogin
    assert roles[APP_USER_ROLE].rolcanlogin
    assert not roles[APP_ADMIN_ROLE].rolcanlogin


def test_the_app_connects_as_app_user(test_database: object) -> None:
    with get_engine().connect() as conn:
        assert conn.scalar(text("SELECT current_user")) == APP_USER_ROLE


def test_app_owner_owns_the_database_and_every_table(owner_engine: Engine) -> None:
    with owner_engine.connect() as conn:
        assert (
            conn.scalar(
                text(
                    "SELECT pg_get_userbyid(datdba) FROM pg_database "
                    "WHERE datname = current_database()"
                )
            )
            == APP_OWNER_ROLE
        )
        others = conn.scalars(
            text(
                "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'S') "
                "AND pg_get_userbyid(c.relowner) <> :owner"
            ),
            {"owner": APP_OWNER_ROLE},
        ).all()
    assert others == []


@pytest.mark.parametrize(
    "statement",
    [
        "TRUNCATE notifications",  # TRUNCATE ignores row-level security
        "TRUNCATE users CASCADE",
        "SELECT * FROM alembic_version",
        "CREATE TABLE sneaky (id int)",
        "ALTER TABLE notifications DISABLE ROW LEVEL SECURITY",
        "SET ROLE app_owner",
    ],
)
def test_app_user_is_refused(clean_state: None, statement: str) -> None:
    with get_engine().connect() as conn, pytest.raises(ProgrammingError):
        conn.execute(text(statement))


def test_setup_is_safe_to_run_again(clean_state: None) -> None:
    assert setup_roles(get_settings()) == 0
    with get_engine().connect() as conn:  # the app_user password still works
        assert conn.scalar(text("SELECT 1")) == 1


def test_setup_hands_tables_to_app_owner(owner_engine: Engine) -> None:
    """Databases migrated before S-2.4 have tables owned by the superuser."""
    su = create_engine(superuser_url(get_settings()), poolclass=NullPool)
    try:
        with su.begin() as conn:
            conn.execute(text("CREATE TABLE made_by_superuser (id int)"))
        assert setup_roles(get_settings()) == 1
        with owner_engine.begin() as conn:
            owner = conn.scalar(
                text("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE relname = :t"),
                {"t": "made_by_superuser"},
            )
            assert owner == APP_OWNER_ROLE
            conn.execute(text("DROP TABLE made_by_superuser"))
    finally:
        su.dispose()


def test_every_user_table_has_row_level_security(owner_engine: Engine) -> None:
    """Any table with a user_id column holds a user's data: it needs RLS and all four policies."""
    with owner_engine.connect() as conn:
        tables = conn.execute(
            text(
                "SELECT c.relname, c.relrowsecurity FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "JOIN information_schema.columns col "
                "  ON col.table_schema = n.nspname AND col.table_name = c.relname "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') "
                "AND col.column_name = 'user_id'"
            )
        ).all()
        assert tables, "expected at least the notifications table"
        for name, rls in tables:
            assert rls, f"{name} has a user_id column but row-level security is off"
            commands = set(
                conn.scalars(text("SELECT cmd FROM pg_policies WHERE tablename = :t"), {"t": name})
            )
            assert commands >= COMMANDS, f"{name} is missing policies: {COMMANDS - commands}"


# --- Scope ---


def test_an_unscoped_session_has_no_user(db: Session) -> None:
    assert db.scalar(CURRENT_USER_ID) is None
    assert scoped_user_id(db) is None


def test_the_scope_lasts_across_commits_and_rollbacks(db: Session) -> None:
    user = make_user(db)
    with user_session(user.id) as session:
        assert scoped_user_id(session) == user.id
        assert session.scalar(CURRENT_USER_ID) == str(user.id)
        session.commit()
        assert session.scalar(CURRENT_USER_ID) == str(user.id)
        session.rollback()
        assert session.scalar(CURRENT_USER_ID) == str(user.id)


def test_scoping_an_open_transaction_applies_at_once(db: Session) -> None:
    user = make_user(db)
    with get_sessionmaker()() as session:
        assert session.scalar(CURRENT_USER_ID) is None  # opens a transaction
        scope_to_user(session, user.id)
        assert session.scalar(CURRENT_USER_ID) == str(user.id)


def test_a_session_cant_switch_users(db: Session) -> None:
    user = make_user(db)
    with user_session(user.id) as session:
        scope_to_user(session, user.id)  # the same user again is fine
        with pytest.raises(RuntimeError):
            scope_to_user(session, uuid.uuid4())


# A tiny app with one endpoint that reports the scope of its request's session.
probe = FastAPI()


@probe.get("/scope")
def report_scope(session: UserDB) -> dict[str, str | None]:
    session.commit()  # a commit mid-request must not drop the scope
    return {"user_id": session.scalar(CURRENT_USER_ID)}


def test_signed_in_requests_are_scoped_to_the_user(db: Session) -> None:
    user = make_user(db)
    settings = get_settings()
    token = SessionStore(
        get_redis(), settings.session_ttl_seconds, settings.session_max_age_seconds
    ).create(user.id)
    with TestClient(probe) as client:
        assert client.get("/scope").status_code == 401
        client.cookies.set(settings.session_cookie_name, token)
        assert client.get("/scope").json() == {"user_id": str(user.id)}

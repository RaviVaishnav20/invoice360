"""SQLAlchemy base, engine and sessions. Models inherit from Base; Alembic reads Base.metadata.

The engine connects as `app_user` (DATABASE_URL), so row-level security applies to every query
(architecture §13). A session scoped to a user with `scope_to_user` sets `app.user_id` at the start
of each of its transactions (`set_config(..., true)` is `SET LOCAL`), so the database shows and
accepts only that user's rows in user-owned tables. An unscoped session sees none of them.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Connection, Engine, MetaData, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, SessionTransaction, sessionmaker

from app.config import get_settings

# Stable constraint names, so Alembic autogenerate produces predictable migrations.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# The setting row-level security policies read (see app.rls), and where a session keeps its user.
USER_ID_SETTING = "app.user_id"
_SCOPE_KEY = "app_user_id"
_SET_USER_ID = text("SELECT set_config(:name, :user_id, true)")


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


@lru_cache
def get_engine() -> Engine:
    # A failed query's message leaves out its parameters: they are the user's data (§15). The
    # database's own detail (a duplicate key's value) can still be in it, so don't log it whole.
    return create_engine(
        get_settings().secret("database_url").get_secret_value(),
        pool_pre_ping=True,
        hide_parameters=True,
    )


@lru_cache
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one database session per request. `get_current_user` scopes it to the
    signed-in user (FastAPI hands every dependency of a request the same session)."""
    with get_sessionmaker()() as session:
        yield session


def _set_user_id(connection: Connection, user_id: str) -> None:
    connection.execute(_SET_USER_ID, {"name": USER_ID_SETTING, "user_id": user_id})


@event.listens_for(Session, "after_begin")
def _apply_user_scope(
    session: Session, transaction: SessionTransaction, connection: Connection
) -> None:
    """Every transaction of a scoped session starts with `SET LOCAL app.user_id`, including the
    ones that begin after a commit in the middle of a request."""
    user_id = session.info.get(_SCOPE_KEY)
    if user_id is not None:
        _set_user_id(connection, user_id)


def scope_to_user(session: Session, user_id: uuid.UUID) -> None:
    """Limit `session` to one user's rows, from its current transaction (if one is open) on."""
    current = session.info.get(_SCOPE_KEY)
    if current is not None and current != str(user_id):
        raise RuntimeError("This session is already scoped to another user.")
    session.info[_SCOPE_KEY] = str(user_id)
    if session.in_transaction():
        _set_user_id(session.connection(), str(user_id))


def scoped_user_id(session: Session) -> uuid.UUID | None:
    """The user `session` is scoped to, if any."""
    user_id = session.info.get(_SCOPE_KEY)
    return uuid.UUID(user_id) if user_id is not None else None


@contextmanager
def acting_for(session: Session, user_id: uuid.UUID) -> Iterator[None]:
    """Reach one other user's rows for the statements in the block, in the session's current
    transaction, then go back to the session's own user. Only for an admin action that must commit
    together with the change it belongs to; don't commit inside."""
    session.flush()  # pending changes belong to the session's own user
    connection = session.connection()
    _set_user_id(connection, str(user_id))
    try:
        yield
    except BaseException:
        session.rollback()  # the setting ends with the transaction
        raise
    _set_user_id(connection, session.info.get(_SCOPE_KEY) or "")


@contextmanager
def user_session(user_id: uuid.UUID) -> Iterator[Session]:
    """A session scoped to one user, for scripts and background jobs."""
    with get_sessionmaker()() as session:
        scope_to_user(session, user_id)
        yield session

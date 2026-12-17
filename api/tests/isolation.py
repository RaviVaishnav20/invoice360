"""`assert_isolated`: proof that row-level security keeps one user's rows from another (S-2.4).

Every user-owned table gets a test like this (CLAUDE.md, "Data isolation"):

    def make_thing(db: Session, user_id: uuid.UUID) -> uuid.UUID:
        thing = Thing(user_id=user_id, ...)
        db.add(thing)
        db.flush()
        return thing.id

    def test_things_are_isolated(clean_state: None) -> None:
        assert_isolated("things", make_thing)

The factory inserts one row owned by `user_id` through `db`, a session already scoped to that user,
and returns the row's `id`. The table needs a `user_id` column and an `id` primary key with a
database default. All checks run with raw SQL as app_user, the role the API uses.
"""

import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.db import USER_ID_SETTING, get_engine, get_sessionmaker, user_session
from tests.helpers import make_user

RowFactory = Callable[[Session, uuid.UUID], uuid.UUID]

INSUFFICIENT_PRIVILEGE = "42501"  # SQLSTATE of a row-level security violation


def _scope(conn: Connection, user_id: uuid.UUID | str) -> None:
    conn.execute(
        text("SELECT set_config(:name, :value, true)"),
        {"name": USER_ID_SETTING, "value": str(user_id)},
    )


def _visible_ids(conn: Connection, table: str) -> set[Any]:
    return set(conn.scalars(text(f'SELECT id FROM "{table}"')))  # noqa: S608 - table is ours


def _assert_refused(conn: Connection, statement: str, params: dict[str, Any], what: str) -> None:
    try:
        with conn.begin_nested():  # rolls back to here when the statement fails
            conn.execute(text(statement), params)
    except DBAPIError as exc:
        assert getattr(exc.orig, "sqlstate", None) == INSUFFICIENT_PRIVILEGE, exc
    else:
        raise AssertionError(f"row-level security allowed it: {what}")


def assert_isolated(table: str, factory: RowFactory) -> None:
    """Users A and B each own one row of `table`. As app_user scoped to B, A's row can't be read,
    changed, deleted or created, and B can't hand a row to A. Without a scope nothing is visible.
    A still sees and keeps exactly their own row."""
    assert table.isidentifier() and table.lower() == table, table
    tag = uuid.uuid4().hex[:8]
    with get_sessionmaker()() as db:
        a = make_user(db, email=f"isolation-a-{tag}@example.com", name="Isolation A").id
        b = make_user(db, email=f"isolation-b-{tag}@example.com", name="Isolation B").id
    rows: dict[uuid.UUID, uuid.UUID] = {}
    for owner in (a, b):
        with user_session(owner) as db:
            rows[owner] = factory(db, owner)
            db.commit()
    row_a, row_b = rows[a], rows[b]

    with get_engine().connect() as conn:
        with conn.begin():
            assert conn.scalar(text("SELECT current_user")) == "app_user"
            assert conn.scalar(
                text("SELECT relrowsecurity FROM pg_class WHERE oid = CAST(:t AS regclass)"),
                {"t": table},
            ), f"row-level security is not enabled on {table}"
            others = [
                c
                for c in conn.scalars(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :t "
                        "ORDER BY ordinal_position"
                    ),
                    {"t": table},
                )
                if c not in ("id", "user_id")
            ]
        # A copy of B's row, owned by A (the id comes from the column default).
        quoted = [f'"{c}"' for c in others]
        target = ", ".join(["user_id", *quoted])
        source = ", ".join([":a", *quoted])
        copy_as_a = (
            f'INSERT INTO "{table}" ({target}) '  # noqa: S608 - names come from the catalog
            f'SELECT {source} FROM "{table}" WHERE id = :row_b'
        )

        t = f'"{table}"'
        # Scoped to B. Everything here is rolled back, so a leaky policy can't damage A's row.
        with conn.begin() as as_b:
            _scope(conn, b)
            seen = _visible_ids(conn, table)
            assert seen == {row_b}, f"B sees {len(seen)} row(s) of {table}, expected only theirs"
            by_id = text(f"SELECT count(*) FROM {t} WHERE id = :id")  # noqa: S608
            assert conn.scalar(by_id, {"id": row_a}) == 0, "B can read A's row by id"
            update = text(f"UPDATE {t} SET user_id = user_id WHERE id = :id")  # noqa: S608
            assert conn.execute(update, {"id": row_a}).rowcount == 0, "B can update A's row"
            delete = text(f"DELETE FROM {t} WHERE id = :id")  # noqa: S608
            assert conn.execute(delete, {"id": row_a}).rowcount == 0, "B can delete A's row"
            # Blind writes (no WHERE, no column read) skip the SELECT policy: only the UPDATE and
            # DELETE policies stand between B and A's row.
            with conn.begin_nested() as blind:
                blind_update = text(f"UPDATE {t} SET user_id = :b")  # noqa: S608
                touched = conn.execute(blind_update, {"b": b}).rowcount
                assert touched == 1, f"a blind UPDATE by B touched {touched} rows"
                touched = conn.execute(text(f"DELETE FROM {t}")).rowcount  # noqa: S608
                assert touched == 1, f"a blind DELETE by B touched {touched} rows"
                blind.rollback()
            # B can't create a row for A, nor hand their own row over to A.
            _assert_refused(conn, copy_as_a, {"a": a, "row_b": row_b}, "B inserted a row for A")
            # (Blind again: an UPDATE that reads columns is also held back by the SELECT policy.)
            _assert_refused(
                conn,
                f"UPDATE {t} SET user_id = :a",  # noqa: S608
                {"a": a},
                "B handed their row to A",
            )
            as_b.rollback()

        # An empty scope (what a connection reports once a transaction has set it): nothing.
        with conn.begin():
            _scope(conn, "")
            assert _visible_ids(conn, table) == set(), "rows are visible with an empty scope"

    # Never set, on a brand-new connection: nothing visible either.
    fresh = create_engine(get_engine().url, poolclass=NullPool)
    try:
        with fresh.connect() as conn:
            assert _visible_ids(conn, table) == set(), "rows are visible without a user scope"
    finally:
        fresh.dispose()

    # Scoped to A: their row is still there, untouched.
    with get_engine().connect() as conn, conn.begin():
        _scope(conn, a)
        assert _visible_ids(conn, table) == {row_a}, "A no longer sees exactly their own row"

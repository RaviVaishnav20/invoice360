"""Security pass (S-33.5, architecture §13 and §15): checks across the whole schema, and the
API's security headers.

Every table with a `user_id` column holds a user's data, so it needs row-level security (checked
in test_isolation.py) and an isolation test that calls `assert_isolated` with its name. The test
files are read, not run, to find those names: a literal first argument, or the table names of the
`parametrize` list feeding the test that calls it.
"""

import ast
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from app import health
from app.db import get_engine
from app.main import app

TESTS = Path(__file__).parent


def _parametrized_tables(func: ast.FunctionDef) -> set[str]:
    """The string first item of each tuple in the function's `parametrize` lists."""
    found: set[str] = set()
    for decorator in func.decorator_list:
        if not (isinstance(decorator, ast.Call) and len(decorator.args) >= 2):
            continue
        if not ast.unparse(decorator.func).endswith("parametrize"):
            continue
        values = decorator.args[1]
        if isinstance(values, ast.List | ast.Tuple):
            for item in values.elts:
                if (
                    isinstance(item, ast.Tuple)
                    and item.elts
                    and isinstance(item.elts[0], ast.Constant)
                    and isinstance(item.elts[0].value, str)
                ):
                    found.add(item.elts[0].value)
    return found


def tables_with_isolation_tests() -> set[str]:
    tables: set[str] = set()
    for path in TESTS.glob("test_*.py"):
        tree = ast.parse(path.read_text(), filename=str(path))
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef) or not func.name.startswith("test"):
                continue
            for node in ast.walk(func):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "assert_isolated"
                    and node.args
                ):
                    continue
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    tables.add(first.value)
                else:
                    tables |= _parametrized_tables(func)
    return tables


def user_tables(engine: Engine) -> set[str]:
    with engine.connect() as conn:
        return set(
            conn.scalars(
                text(
                    "SELECT c.table_name FROM information_schema.columns c "
                    "JOIN information_schema.tables t "
                    "  ON t.table_schema = c.table_schema AND t.table_name = c.table_name "
                    "WHERE c.table_schema = 'public' AND c.column_name = 'user_id' "
                    "AND t.table_type = 'BASE TABLE'"
                )
            )
        )


def test_the_reader_finds_literal_and_parametrized_tables() -> None:
    found = tables_with_isolation_tests()
    assert "notifications" in found  # assert_isolated("notifications", ...)
    assert "document_pages" in found  # from a parametrize list


def test_every_user_table_has_an_isolation_test(owner_engine: Engine) -> None:
    tables = user_tables(owner_engine)
    assert tables, "expected user tables"
    missing = tables - tables_with_isolation_tests()
    assert not missing, f"user tables without an isolation test: {sorted(missing)}"


# --- Headers ---


def test_api_answers_carry_security_headers() -> None:
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"


def test_errors_carry_them_too() -> None:
    with TestClient(app) as client:
        response = client.get("/auth/me")
    assert response.status_code == 401
    assert response.headers["x-frame-options"] == "DENY"


def test_a_failed_query_never_repeats_its_values(clean_state: None) -> None:
    """Its message can reach a log, and its values are the user's data (S-34.27)."""
    for engine in (get_engine(), health._engine()):
        with engine.connect() as conn, pytest.raises(DBAPIError) as failed:
            conn.execute(text("SELECT :name FROM no_such_table"), {"name": "Lata Menon"})
        assert "Lata Menon" not in str(failed.value)

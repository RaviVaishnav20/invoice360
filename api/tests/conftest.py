"""Shared pytest setup.

Tests never touch the dev database or the dev Redis data. At import time APP_ENCRYPTION_KEY is set
to a throwaway key, DATABASE_URL is pointed at `invoice360_test` (same server and user) and
REDIS_URL at Redis database 15; once per session that database is dropped, recreated and migrated
to head.
"""

import os
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session

from app.config import get_settings

TEST_DB_NAME = "invoice360_test"
TEST_REDIS_DB = 15
API_ROOT = Path(__file__).resolve().parent.parent


def _test_url() -> URL:
    return make_url(get_settings().database_url.get_secret_value()).set(database=TEST_DB_NAME)


# Tests use a throwaway encryption key, never the developer's real one.
os.environ["APP_ENCRYPTION_KEY"] = Fernet.generate_key().decode("ascii")

# Point the app at the test database before any test imports app code that caches settings.
get_settings.cache_clear()
TEST_DATABASE_URL = _test_url()
os.environ["DATABASE_URL"] = TEST_DATABASE_URL.render_as_string(hide_password=False)
_redis_parts = urlsplit(get_settings().redis_url.get_secret_value())
os.environ["REDIS_URL"] = urlunsplit(_redis_parts._replace(path=f"/{TEST_REDIS_DB}"))
get_settings.cache_clear()


def alembic_config(url: URL) -> Config:
    cfg = Config(str(API_ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = url.render_as_string(hide_password=False)
    cfg.attributes["configure_logger"] = False
    return cfg


def _recreate_database(url: URL) -> None:
    assert url.database is not None and url.database.endswith("_test"), (
        "refusing to drop a database that is not a test database"
    )
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    finally:
        admin.dispose()


@pytest.fixture(scope="session", autouse=True)
def test_database() -> Iterator[URL]:
    """Fresh `invoice360_test`, migrated to head, for the whole test session."""
    _recreate_database(TEST_DATABASE_URL)
    command.upgrade(alembic_config(TEST_DATABASE_URL), "head")
    yield TEST_DATABASE_URL


@pytest.fixture
def clean_state(test_database: URL) -> Iterator[None]:
    """Empty user tables and test Redis before and after a test."""

    def wipe() -> None:
        from app.db import get_engine
        from app.redis_client import get_redis

        client = get_redis()
        assert client.connection_pool.connection_kwargs.get("db") == TEST_REDIS_DB
        client.flushdb()
        with get_engine().begin() as conn:
            conn.execute(text("TRUNCATE users CASCADE"))

    wipe()
    yield
    wipe()


@pytest.fixture
def db(clean_state: None) -> Iterator[Session]:
    from app.db import get_sessionmaker

    with get_sessionmaker()() as session:
        yield session

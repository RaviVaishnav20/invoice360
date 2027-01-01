"""Shared pytest setup.

Tests never touch the dev database or the dev Redis data. At import time APP_ENCRYPTION_KEY is set
to a throwaway key, DATABASE_URL and DATABASE_OWNER_URL are pointed at `invoice360_test` (same
server and roles), REDIS_URL at Redis database 15 and STORAGE_PATH at a temporary folder. Once
per session the superuser drops and recreates that database, the roles are set up
(`app.db_roles`), and it is migrated to head as app_owner. The app, and so every test, connects
as app_user, so row-level security applies.
"""

import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.db_roles import setup as setup_roles
from app.db_roles import superuser_url

TEST_DB_NAME = "invoice360_test"
TEST_REDIS_DB = 15
API_ROOT = Path(__file__).resolve().parent.parent


# Tests use a throwaway encryption key, never the developer's real one.
os.environ["APP_ENCRYPTION_KEY"] = Fernet.generate_key().decode("ascii")
# Tests talk plain http to the test client: an https APP_BASE_URL in the developer's .env (the
# phone hostname) would mark the session cookie Secure, and the client would drop it.
os.environ["APP_BASE_URL"] = "http://localhost:3000"
# Uploaded files go to a throwaway folder, never the dev storage volume.
TEST_STORAGE_PATH = Path(tempfile.mkdtemp(prefix="invoice360-test-files-"))
os.environ["STORAGE_PATH"] = str(TEST_STORAGE_PATH)
# The developer's AI rate limits (S-17.2) don't apply: tests that want one build their own limiter.
os.environ["LLM_RATE_LIMITS"] = "{}"
# Nor do the request rate limits (S-33.5): many tests sign in or upload more than a minute allows.
# tests/test_request_limits.py lowers them for its own tests.
for _limit in ("SIGN_IN_FAILURES", "UPLOAD", "TOKENS", "TOKEN_UPLOAD"):
    os.environ[f"RATE_LIMIT_{_limit}_PER_MINUTE"] = "100000"
# Statements are read from their images unless a test turns text-first on (S-34.24).
os.environ["STATEMENT_TEXT_FIRST"] = "false"

# Point the app at the test database before any test imports app code that caches settings.
get_settings.cache_clear()
_settings = get_settings()
TEST_DATABASE_URL = make_url(_settings.secret("database_url").get_secret_value()).set(
    database=TEST_DB_NAME
)
TEST_OWNER_URL = make_url(_settings.secret("database_owner_url").get_secret_value()).set(
    database=TEST_DB_NAME
)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL.render_as_string(hide_password=False)
os.environ["DATABASE_OWNER_URL"] = TEST_OWNER_URL.render_as_string(hide_password=False)
_redis_parts = urlsplit(_settings.secret("redis_url").get_secret_value())
os.environ["REDIS_URL"] = urlunsplit(_redis_parts._replace(path=f"/{TEST_REDIS_DB}"))
get_settings.cache_clear()


def alembic_config(url: URL) -> Config:
    cfg = Config(str(API_ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = url.render_as_string(hide_password=False)
    cfg.attributes["configure_logger"] = False
    return cfg


def _recreate_database(name: str) -> None:
    assert name.endswith("_test"), "refusing to drop a database that is not a test database"
    admin = create_engine(
        superuser_url(get_settings(), "postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool
    )
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        admin.dispose()


@pytest.fixture(scope="session", autouse=True)
def test_database() -> Iterator[URL]:
    """Fresh `invoice360_test` owned by app_owner and migrated to head, for the whole session.
    Yields the app_user URL the app uses."""
    _recreate_database(TEST_DB_NAME)
    setup_roles(get_settings())
    command.upgrade(alembic_config(TEST_OWNER_URL), "head")
    yield TEST_DATABASE_URL
    shutil.rmtree(TEST_STORAGE_PATH, ignore_errors=True)


@pytest.fixture(scope="session")
def owner_engine(test_database: URL) -> Iterator[Engine]:
    """The test database as app_owner: sees every row (owners bypass row-level security). For
    setup, cleanup and checks only; the app never connects like this."""
    engine = create_engine(TEST_OWNER_URL, poolclass=NullPool)
    yield engine
    engine.dispose()


@pytest.fixture
def clean_state(owner_engine: Engine) -> Iterator[None]:
    """Empty user tables, test Redis and test file storage before and after a test."""

    def wipe() -> None:
        from app.redis_client import get_redis

        client = get_redis()
        assert client.connection_pool.connection_kwargs.get("db") == TEST_REDIS_DB
        client.flushdb()
        # As app_owner: app_user may not TRUNCATE (it ignores row-level security). CASCADE
        # empties every table that references users; global tables are named too.
        with owner_engine.begin() as conn:
            conn.execute(
                text(
                    "TRUNCATE users, merchants, invoice_types, type_proposals, fx_rates, "
                    "categories, products, merchant_aliases, merchant_categories CASCADE"
                )
            )
        for child in TEST_STORAGE_PATH.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()

    wipe()
    yield
    wipe()


@pytest.fixture
def db(clean_state: None) -> Iterator[Session]:
    from app.db import get_sessionmaker

    with get_sessionmaker()() as session:
        yield session


@pytest.fixture(autouse=True)
def eager_pipeline(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Pipeline tasks run inline in tests (no worker, no broker), the stub stages don't wait, and
    triage, extraction, contract reading, statement identification (S-25.1) and pages (S-25.2),
    the type generator, item categorisation, product matching, merchant naming (S-26.1),
    transaction typing (S-26.2) and the Gmail quick read (S-31.2) answer from recorded fixtures."""
    from app.pipeline import tasks
    from app.worker import celery_app
    from tests.pipeline_helpers import (
        fake_contract,
        fake_email_label,
        fake_extract,
        fake_generate,
        fake_identify,
        fake_item_category,
        fake_merchant,
        fake_product_match,
        fake_statement_pages,
        fake_triage,
        fake_txn_type,
    )

    monkeypatch.setattr(tasks, "STUB_STAGE_SECONDS", 0)
    # Every upload reads as the same fake invoice, so the near-duplicate check (S-17.4) is off
    # unless a test turns it on.
    monkeypatch.setattr(tasks, "CHECK_DUPLICATES", False)
    # Tests never call real AI: triage answers "an invoice" and extraction reads it, unless a test
    # sets its own answer.
    fake_triage(monkeypatch)
    fake_extract(monkeypatch)
    fake_contract(monkeypatch)
    fake_generate(monkeypatch)
    fake_identify(monkeypatch)
    fake_statement_pages(monkeypatch)
    fake_item_category(monkeypatch)
    fake_product_match(monkeypatch)
    fake_merchant(monkeypatch)
    fake_txn_type(monkeypatch)
    fake_email_label(monkeypatch)
    celery_app.conf.task_always_eager = True
    yield
    celery_app.conf.task_always_eager = False

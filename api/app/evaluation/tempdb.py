"""A throwaway database for one eval run, so evaluation never touches the dev data.

`temporary_database()` creates `invoice360_eval_<utc timestamp>` as the superuser, sets up the
roles and ownership (`app.db_roles.setup`), migrates it to head as app_owner, and points the app
at it: `DATABASE_URL`, `DATABASE_OWNER_URL` and a temporary `STORAGE_PATH` are set in this
process's environment, and the cached settings, engine and session factory are cleared. The
invoice types under `schemas/types/` are then seeded (as `make seed-types` does), so samples are
read with the type versions the app uses, not only the generic extractor. On exit the database is
dropped and the folder removed, even after an error, and the environment is put back.
"""

import datetime as dt
import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.db import get_engine, get_sessionmaker
from app.db_roles import setup as setup_roles
from app.db_roles import superuser_url
from app.registry.seed import seed_types
from app.storage import get_storage

PREFIX = "invoice360_eval_"
API_ROOT = Path(__file__).resolve().parents[2]
_ENV = ("DATABASE_URL", "DATABASE_OWNER_URL", "STORAGE_PATH")


def database_name(now: dt.datetime | None = None) -> str:
    stamp = (now or dt.datetime.now(dt.UTC)).strftime("%Y%m%d_%H%M%S_%f")
    return f"{PREFIX}{stamp}"


def _check_name(name: str) -> None:
    if not name.startswith(PREFIX) or not name.replace("_", "").isalnum():
        raise ValueError(f"refusing to create or drop {name!r}: not an eval database")


def _admin(sql: str, name: str) -> None:
    _check_name(name)
    engine = create_engine(
        superuser_url(get_settings(), "postgres"),
        isolation_level="AUTOCOMMIT",
        poolclass=NullPool,
        hide_parameters=True,
    )
    try:
        with engine.connect() as conn:
            conn.execute(text(sql.format(name=name)))
    finally:
        engine.dispose()


def create_database(name: str) -> None:
    _admin('CREATE DATABASE "{name}"', name)


def drop_database(name: str) -> None:
    _admin('DROP DATABASE IF EXISTS "{name}" WITH (FORCE)', name)


def _clear_caches() -> None:
    get_engine().dispose()
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()
    get_storage.cache_clear()
    get_settings.cache_clear()


def _migrate(owner_url: str) -> None:
    cfg = Config(str(API_ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = owner_url
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")


def _seed_types() -> None:
    with get_sessionmaker()() as db:
        seed_types(db, get_settings().schemas_path)
        db.commit()


@contextmanager
def temporary_database(name: str | None = None) -> Iterator[str]:
    """Create, migrate and use a throwaway database; yields its name."""
    name = name or database_name()
    _check_name(name)
    settings = get_settings()
    user_url = make_url(settings.secret("database_url").get_secret_value()).set(database=name)
    owner_url = make_url(settings.secret("database_owner_url").get_secret_value()).set(
        database=name
    )
    saved = {key: os.environ.get(key) for key in _ENV}
    storage = Path(tempfile.mkdtemp(prefix="invoice360-eval-files-"))

    create_database(name)
    try:
        os.environ["DATABASE_URL"] = user_url.render_as_string(hide_password=False)
        os.environ["DATABASE_OWNER_URL"] = owner_url.render_as_string(hide_password=False)
        os.environ["STORAGE_PATH"] = str(storage)
        _clear_caches()
        setup_roles(get_settings(), name)
        _migrate(owner_url.render_as_string(hide_password=False))
        _seed_types()
        yield name
    finally:
        _clear_caches()
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        get_settings.cache_clear()
        drop_database(name)
        shutil.rmtree(storage, ignore_errors=True)

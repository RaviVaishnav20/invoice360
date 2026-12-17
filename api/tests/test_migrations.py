"""The test database is created and migrated automatically by the session fixture."""

from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

from tests.conftest import TEST_OWNER_URL, alembic_config


def test_test_database_is_separate_from_dev(test_database: URL) -> None:
    assert test_database.database == "invoice360_test"


def test_test_database_is_at_head(test_database: URL) -> None:
    head = ScriptDirectory.from_config(alembic_config(test_database)).get_current_head()
    engine = create_engine(TEST_OWNER_URL)  # app_user can't read alembic_version
    try:
        with engine.connect() as conn:
            current = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    finally:
        engine.dispose()
    assert head is not None
    assert current == head


def test_migrations_have_a_single_head(test_database: URL) -> None:
    heads = ScriptDirectory.from_config(alembic_config(test_database)).get_heads()
    assert len(heads) == 1

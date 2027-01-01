"""Production settings of the API (S-36.8, review L7): no docs or schema outside development."""

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app


@pytest.fixture
def app_env(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    def make(value: str | None) -> TestClient:
        if value is None:
            monkeypatch.delenv("APP_ENV", raising=False)
        else:
            monkeypatch.setenv("APP_ENV", value)
        get_settings.cache_clear()
        return TestClient(create_app())

    yield make
    get_settings.cache_clear()


@pytest.mark.parametrize("env", ["production", None])
@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_docs_and_schema_are_off_in_production(app_env, env: str | None, path: str) -> None:  # type: ignore[no-untyped-def]
    assert app_env(env).get(path).status_code == 404


@pytest.mark.parametrize("path", ["/docs", "/openapi.json"])
def test_docs_and_schema_are_served_in_development(app_env, path: str) -> None:  # type: ignore[no-untyped-def]
    assert app_env("development").get(path).status_code == 200

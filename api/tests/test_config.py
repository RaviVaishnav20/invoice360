"""Settings: required variables fail fast by name, and secret values are masked."""

import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from app.config import Settings, SettingsError, Stage, get_settings

API_ROOT = Path(__file__).resolve().parent.parent

SECRET_DB_PASSWORD = "db-pw-should-not-leak"  # noqa: S105 - test value
SECRET_OWNER_PASSWORD = "owner-pw-should-not-leak"  # noqa: S105 - test value
SECRET_SUPERUSER_PASSWORD = "superuser-pw-should-not-leak"  # noqa: S105 - test value
SECRET_API_KEY = "foundry-key-should-not-leak"  # noqa: S105 - test value
SECRET_GOOGLE = "google-secret-should-not-leak"  # noqa: S105 - test value


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """A complete environment with known secret values; settings cache cleared around the test.
    AI routing variables from the developer's .env are removed, so tests see the defaults."""
    for name in list(os.environ):
        if name.startswith(("LLM_", "CLAUDE_DEPLOYMENT_", "GPT_DEPLOYMENT_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv(
        "DATABASE_URL",
        f"postgresql+psycopg://app_user:{SECRET_DB_PASSWORD}@db:5432/invoice360_test",
    )
    monkeypatch.setenv(
        "DATABASE_OWNER_URL",
        f"postgresql+psycopg://app_owner:{SECRET_OWNER_PASSWORD}@db:5432/invoice360_test",
    )
    monkeypatch.setenv("POSTGRES_PASSWORD", SECRET_SUPERUSER_PASSWORD)
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("APP_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:3000")
    monkeypatch.setenv("STORAGE_PATH", "/data/files")
    monkeypatch.setenv("FOUNDRY_CLAUDE_API_KEY", SECRET_API_KEY)
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", SECRET_GOOGLE)
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


def _all_secrets(settings: Settings) -> list[str]:
    return [
        SECRET_DB_PASSWORD,
        SECRET_OWNER_PASSWORD,
        SECRET_SUPERUSER_PASSWORD,
        SECRET_API_KEY,
        SECRET_GOOGLE,
        settings.app_encryption_key.get_secret_value(),
    ]


def test_loads_complete_environment(env: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    assert str(settings.app_base_url) == "http://localhost:3000/"
    assert settings.foundry_claude_api_key is not None
    assert settings.foundry_claude_api_key.get_secret_value() == SECRET_API_KEY


def test_repr_and_str_mask_secrets(env: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    for text in (repr(settings), str(settings), f"{settings}"):
        for secret in _all_secrets(settings):
            assert secret not in text
    assert "**********" in repr(settings)


def test_logging_settings_masks_secrets(
    env: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings = get_settings()
    with caplog.at_level(logging.INFO):
        logging.getLogger("test").info("settings: %s / %r", settings, settings)
    for secret in _all_secrets(settings):
        assert secret not in caplog.text


@pytest.mark.parametrize(
    "name",
    [
        "DATABASE_URL",
        "DATABASE_OWNER_URL",
        "POSTGRES_PASSWORD",
        "REDIS_URL",
        "APP_ENCRYPTION_KEY",
        "APP_BASE_URL",
        "STORAGE_PATH",
    ],
)
def test_missing_required_variable_is_named(env: pytest.MonkeyPatch, name: str) -> None:
    env.delenv(name)
    with pytest.raises(SettingsError, match=f"Missing required environment variable.*{name}"):
        get_settings()


def test_blank_variable_counts_as_missing(env: pytest.MonkeyPatch) -> None:
    env.setenv("DATABASE_URL", "")
    with pytest.raises(SettingsError, match="DATABASE_URL"):
        get_settings()


def test_invalid_encryption_key_is_named_without_its_value(env: pytest.MonkeyPatch) -> None:
    env.setenv("APP_ENCRYPTION_KEY", "not-a-real-key-value")
    with pytest.raises(SettingsError) as info:
        get_settings()
    message = str(info.value)
    assert "APP_ENCRYPTION_KEY" in message
    assert "not-a-real-key-value" not in message
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__


@pytest.mark.parametrize(
    ("url", "secure", "hostname"),
    [
        ("http://localhost:3000", False, "localhost"),
        ("https://invoices.example.com", True, "invoices.example.com"),
        ("https://invoices.example.com/", True, "invoices.example.com"),
    ],
)
def test_base_url_sets_secure_cookies_and_hostname(
    env: pytest.MonkeyPatch, url: str, secure: bool, hostname: str
) -> None:
    env.setenv("APP_BASE_URL", url)
    settings = get_settings()
    assert settings.cookie_secure is secure
    assert settings.app_hostname == hostname


@pytest.mark.parametrize(
    "url",
    [
        "https://invoices.example.com/app",
        "https://invoices.example.com/?x=1",
        "https://user@invoices.example.com",
        "not a url",
    ],
)
def test_base_url_must_be_an_origin(env: pytest.MonkeyPatch, url: str) -> None:
    env.setenv("APP_BASE_URL", url)
    with pytest.raises(SettingsError, match="APP_BASE_URL"):
        get_settings()


@pytest.mark.parametrize(
    ("name", "url", "problem"),
    [
        (
            "DATABASE_URL",
            f"postgresql+psycopg://invoice360:{SECRET_DB_PASSWORD}@db:5432/invoice360_test",
            "must connect as the app_user role",
        ),
        (
            "DATABASE_OWNER_URL",
            f"postgresql+psycopg://app_user:{SECRET_OWNER_PASSWORD}@db:5432/invoice360_test",
            "must connect as the app_owner role",
        ),
        ("DATABASE_URL", "postgresql+psycopg://app_user@db:5432/invoice360_test", "password"),
        ("DATABASE_OWNER_URL", f"not a url {SECRET_OWNER_PASSWORD}", "must be a database URL"),
    ],
)
def test_database_urls_must_use_their_role(
    env: pytest.MonkeyPatch, name: str, url: str, problem: str
) -> None:
    env.setenv(name, url)
    with pytest.raises(SettingsError) as info:
        get_settings()
    message = str(info.value)
    assert f"Invalid environment variable {name}" in message
    assert problem in message
    assert SECRET_DB_PASSWORD not in message
    assert SECRET_OWNER_PASSWORD not in message


def test_database_urls_must_name_the_same_database(env: pytest.MonkeyPatch) -> None:
    env.setenv(
        "DATABASE_OWNER_URL",
        f"postgresql+psycopg://app_owner:{SECRET_OWNER_PASSWORD}@db:5432/elsewhere",
    )
    with pytest.raises(SettingsError) as info:
        get_settings()
    message = str(info.value)
    assert "DATABASE_URL and DATABASE_OWNER_URL must use the same" in message
    assert SECRET_OWNER_PASSWORD not in message


def test_stage_model_resolves_provider_and_deployment(env: pytest.MonkeyPatch) -> None:
    env.setenv("LLM_EXTRACT_PROVIDER", "gpt")
    env.setenv("LLM_EXTRACT_MODEL_CLASS", "small")
    env.setenv("GPT_DEPLOYMENT_SMALL", "my-gpt-mini")
    settings = get_settings()
    assert settings.stage_model(Stage.EXTRACT) == ("gpt", "my-gpt-mini")
    assert settings.stage_model(Stage.TRIAGE) == ("claude", settings.claude_deployment_small)
    assert settings.stage_model(Stage.GENERATE_TYPE) == ("claude", "claude-opus")


def test_check_command_exits_with_named_variable(env: pytest.MonkeyPatch) -> None:
    env.delenv("DATABASE_URL")
    result = subprocess.run(
        [sys.executable, "-m", "app.config"],
        cwd=API_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "DATABASE_URL" in result.stderr
    assert "Traceback" not in result.stderr


def test_app_refuses_to_start_without_required_variable(env: pytest.MonkeyPatch) -> None:
    from app.main import create_app

    env.delenv("REDIS_URL")
    with pytest.raises(SettingsError, match="REDIS_URL"):
        create_app()


def test_unparseable_json_variable_is_named_without_its_value(env: pytest.MonkeyPatch) -> None:
    env.setenv("LLM_PRICES", '{"secret-deployment": {"input": 5, "output": 25}')  # no last }

    with pytest.raises(SettingsError) as info:
        get_settings()

    message = str(info.value)
    assert "Invalid environment variable LLM_PRICES: not valid JSON" in message
    assert "secret-deployment" not in message
    assert info.value.__cause__ is None

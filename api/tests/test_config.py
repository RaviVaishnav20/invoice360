"""Settings: required variables fail fast by name, and secret values are masked."""

import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from app.config import (
    ROLE_SECRETS,
    SECRET_NAMES,
    Settings,
    SettingsError,
    Stage,
    check,
    get_settings,
    main,
)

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
        settings.secret("app_encryption_key").get_secret_value(),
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


@pytest.mark.parametrize("name", ["APP_BASE_URL", "STORAGE_PATH"])
def test_missing_required_variable_is_named(env: pytest.MonkeyPatch, name: str) -> None:
    env.delenv(name)
    with pytest.raises(SettingsError, match=f"Missing required environment variable.*{name}"):
        get_settings()


@pytest.mark.parametrize(
    "name",
    ["DATABASE_URL", "DATABASE_OWNER_URL", "POSTGRES_PASSWORD", "REDIS_URL", "APP_ENCRYPTION_KEY"],
)
def test_missing_secret_is_named_by_the_full_check(env: pytest.MonkeyPatch, name: str) -> None:
    env.delenv(name)
    with pytest.raises(SettingsError, match=f"Missing required environment variable.*{name}"):
        check()


def test_blank_variable_counts_as_missing(env: pytest.MonkeyPatch) -> None:
    env.setenv("DATABASE_URL", "")
    with pytest.raises(SettingsError, match="DATABASE_URL"):
        check()


# S-36.8: each kind of service starts with only its own secrets.
ROLE_ENV = {
    "migrate": {"DATABASE_URL", "DATABASE_OWNER_URL", "POSTGRES_PASSWORD"},
    "api": {"DATABASE_URL", "REDIS_URL", "APP_ENCRYPTION_KEY"},
    "worker": {"DATABASE_URL", "REDIS_URL", "APP_ENCRYPTION_KEY"},
    "maintenance": {
        "DATABASE_URL",
        "DATABASE_OWNER_URL",
        "POSTGRES_PASSWORD",
        "REDIS_URL",
        "APP_ENCRYPTION_KEY",
    },
    "beat": {"REDIS_URL"},
}


@pytest.mark.parametrize("role", sorted(ROLE_ENV))
def test_each_service_starts_with_only_its_own_secrets(env: pytest.MonkeyPatch, role: str) -> None:
    for name in SECRET_NAMES:
        if name.upper() not in ROLE_ENV[role]:
            env.delenv(name.upper(), raising=False)
    get_settings.cache_clear()
    check(role)  # type: ignore[arg-type]
    assert main(["--role", role]) == 0


@pytest.mark.parametrize(
    ("role", "name"), [(role, name) for role in sorted(ROLE_ENV) for name in sorted(ROLE_ENV[role])]
)
def test_a_service_missing_one_of_its_secrets_names_it(
    env: pytest.MonkeyPatch, role: str, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    env.delenv(name)
    assert main(["--role", role]) == 1
    assert f"Missing required environment variable(s): {name}" in capsys.readouterr().err


def test_role_secrets_are_the_documented_ones() -> None:
    assert {role: {n.upper() for n in names} for role, names in ROLE_SECRETS.items()} == {
        **ROLE_ENV,
        "all": ROLE_ENV["maintenance"],
    }


def test_a_secret_the_service_was_not_given_is_named(env: pytest.MonkeyPatch) -> None:
    env.delenv("POSTGRES_PASSWORD")
    settings = get_settings()
    with pytest.raises(SettingsError, match="POSTGRES_PASSWORD is not set for this service"):
        settings.secret("postgres_password")
    assert settings.secret("redis_url").get_secret_value() == "redis://redis:6379/0"


def test_backups_show_as_set_up_without_the_key(env: pytest.MonkeyPatch) -> None:
    env.delenv("BACKUP_KEY", raising=False)
    env.delenv("BACKUP_KEY_SET", raising=False)
    assert get_settings().backups_configured is False
    env.setenv("BACKUP_KEY_SET", "true")
    get_settings.cache_clear()
    assert get_settings().backups_configured is True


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

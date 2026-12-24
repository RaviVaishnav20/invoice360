"""Backups and restore (S-33.3): round trip, refusals, the weekly schedule and the CLI.

Real pg_dump, pg_restore and age run against the test server. Restores go to a separate database
(`invoice360_restore_test`) and a temp storage folder, never the session's test database.
"""

import datetime as dt
import io
import os
import subprocess
import tarfile
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app import backup
from app.backup import (
    LATEST_NAME,
    BackupError,
    create_backup,
    is_due,
    key_fingerprint,
    restore_backup,
    tasks,
)
from app.backup import __main__ as cli
from app.config import Settings, SettingsError, get_settings
from app.db_roles import connect, superuser_url
from app.documents import service
from tests.conftest import TEST_OWNER_URL, TEST_STORAGE_PATH
from tests.helpers import make_user, signed_in

RESTORE_DB = "invoice360_restore_test"


def _age_key() -> str:
    out = subprocess.run(  # noqa: S603
        [backup._tool("age-keygen")], capture_output=True, text=True, check=True
    ).stdout
    return next(line for line in out.splitlines() if line.startswith("AGE-SECRET-KEY-"))


@pytest.fixture(scope="module")
def age_key() -> str:
    return _age_key()


@pytest.fixture
def settings(age_key: str, tmp_path: Path) -> Settings:
    return get_settings().model_copy(
        update={"backup_key": SecretStr(age_key), "backup_path": tmp_path / "backups"}
    )


@pytest.fixture
def restore_root(tmp_path: Path) -> Path:
    root = tmp_path / "restored-files"
    root.mkdir()
    return root


@pytest.fixture
def restore_db() -> Iterator[str]:
    yield RESTORE_DB
    with connect(superuser_url(get_settings(), "postgres")) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{RESTORE_DB}" WITH (FORCE)')


@pytest.fixture(autouse=True)
def queued_pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Uploads stay `queued`: these tests are about the data, not the pipeline."""
    monkeypatch.setattr(service, "start_pipeline", lambda _user, _doc: None)


def _upload(client: TestClient, name: str) -> None:
    data = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n" + uuid.uuid4().bytes * 8
    resp = client.post("/documents", files=[("files", (name, data, "application/pdf"))])
    assert resp.status_code in (200, 201), resp.text


@pytest.fixture
def two_users_with_documents(db: Session) -> None:
    for email in ("asha@example.com", "ben@example.com"):
        make_user(db, email=email, name=email.split("@")[0].title())
        with signed_in(email) as client:
            _upload(client, "receipt-1.pdf")
            _upload(client, "receipt-2.pdf")


def _counts(database: str) -> dict[str, int]:
    with connect(superuser_url(get_settings(), database)) as conn:
        return backup._table_counts(conn)


def _files(root: Path) -> dict[str, bytes]:
    return {rel: path.read_bytes() for path, rel in backup._stored_files(root)}


def _restore_engine_scalar(query: str) -> object:
    url = make_url(TEST_OWNER_URL.render_as_string(hide_password=False)).set(database=RESTORE_DB)
    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            return conn.scalar(text(query))
    finally:
        engine.dispose()


# --- Round trip ---


@pytest.mark.usefixtures("two_users_with_documents")
def test_backup_then_restore_brings_back_users_documents_and_files(
    settings: Settings, restore_db: str, restore_root: Path
) -> None:
    dest = settings.backup_path / LATEST_NAME
    manifest = create_backup(dest, settings)

    assert dest.is_file()
    assert manifest.tables["users"] == 2
    assert manifest.tables["documents"] == 4
    assert manifest.files == len(_files(TEST_STORAGE_PATH)) > 0
    assert manifest.key_fingerprint == key_fingerprint(settings)
    # Encrypted: no file content or email address in clear.
    raw = dest.read_bytes()
    assert raw.startswith(b"age-encryption.org/v1")
    assert b"asha@example.com" not in raw and b"%PDF" not in raw

    stale = restore_root / "stale" / "old.pdf"
    stale.parent.mkdir()
    stale.write_bytes(b"left from before")

    restored = restore_backup(dest, settings, database=restore_db, storage_root=restore_root)

    assert restored == manifest
    assert _counts(restore_db) == _counts(str(TEST_OWNER_URL.database))
    assert _files(restore_root) == _files(TEST_STORAGE_PATH)
    assert not stale.exists()
    assert not [p for p in restore_root.iterdir() if p.name.startswith(".")]  # staging removed
    emails = _restore_engine_scalar("SELECT string_agg(email, ',' ORDER BY email) FROM users")
    assert emails == "asha@example.com,ben@example.com"
    # Migrated to head and owned by app_owner, like a fresh database.
    assert _restore_engine_scalar("SELECT version_num FROM alembic_version") == (
        manifest.alembic_revision
    )
    owner = _restore_engine_scalar(
        "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()"
    )
    assert owner == "app_owner"


@pytest.mark.usefixtures("clean_state")
def test_backup_replaces_the_same_file_and_skips_hidden_files(settings: Settings) -> None:
    (TEST_STORAGE_PATH / "u1").mkdir()
    (TEST_STORAGE_PATH / "u1" / "a.pdf").write_bytes(b"a")
    (TEST_STORAGE_PATH / "u1" / ".upload-tmp").write_bytes(b"partial")
    dest = settings.backup_path / LATEST_NAME

    first = create_backup(dest, settings)
    (TEST_STORAGE_PATH / "u1" / "b.pdf").write_bytes(b"b")
    second = create_backup(dest, settings)

    assert (first.files, second.files) == (1, 2)
    assert sorted(p.name for p in settings.backup_path.iterdir()) == [LATEST_NAME]


# --- Refusals: nothing is changed ---


@pytest.fixture
def made_backup(settings: Settings, clean_state: None) -> Path:
    (TEST_STORAGE_PATH / "doc.pdf").write_bytes(b"%PDF-1.7 backed up")
    dest = settings.backup_path / LATEST_NAME
    create_backup(dest, settings)
    return dest


def _assert_untouched(restore_root: Path) -> None:
    assert [p.name for p in restore_root.iterdir()] == ["keep.pdf"]
    with connect(superuser_url(get_settings(), "postgres")) as conn:
        found = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (RESTORE_DB,)
        ).fetchone()
    assert found is None


@pytest.fixture
def occupied_root(restore_root: Path) -> Path:
    (restore_root / "keep.pdf").write_bytes(b"current")
    return restore_root


def test_wrong_backup_key_is_refused(
    made_backup: Path, settings: Settings, restore_db: str, occupied_root: Path
) -> None:
    other = settings.model_copy(update={"backup_key": SecretStr(_age_key())})
    with pytest.raises(BackupError, match="wrong BACKUP_KEY"):
        restore_backup(made_backup, other, database=restore_db, storage_root=occupied_root)
    _assert_untouched(occupied_root)


def test_damaged_file_is_refused(
    made_backup: Path, settings: Settings, restore_db: str, occupied_root: Path
) -> None:
    data = bytearray(made_backup.read_bytes())
    data[-40] ^= 0xFF
    made_backup.write_bytes(bytes(data))
    with pytest.raises(BackupError, match="damaged"):
        restore_backup(made_backup, settings, database=restore_db, storage_root=occupied_root)
    _assert_untouched(occupied_root)


def test_other_app_encryption_key_is_refused(
    made_backup: Path, settings: Settings, restore_db: str, occupied_root: Path
) -> None:
    other = settings.model_copy(
        update={"app_encryption_key": SecretStr(Fernet.generate_key().decode())}
    )
    with pytest.raises(BackupError, match="different APP_ENCRYPTION_KEY"):
        restore_backup(made_backup, other, database=restore_db, storage_root=occupied_root)
    _assert_untouched(occupied_root)


def _encrypt_tar(entries: list[tuple[str, bytes]], key: str, dest: Path) -> Path:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    recipient = backup._recipient(key)
    age = [backup._tool("age"), "-r", recipient]
    out = subprocess.run(age, input=buf.getvalue(), capture_output=True, check=True)  # noqa: S603
    dest.write_bytes(out.stdout)
    return dest


@pytest.mark.parametrize(
    "name", ["files/../../escape.pdf", "/etc/cron.d/evil", "notes.txt", "files/../database.dump"]
)
def test_unsafe_or_unexpected_entries_are_refused(
    name: str, settings: Settings, age_key: str, restore_db: str, occupied_root: Path
) -> None:
    source = _encrypt_tar([(name, b"x")], age_key, occupied_root.parent / "evil.backup")
    with pytest.raises(BackupError):
        restore_backup(source, settings, database=restore_db, storage_root=occupied_root)
    _assert_untouched(occupied_root)
    assert not (occupied_root.parent / "escape.pdf").exists()


def test_missing_key_or_file_is_refused(settings: Settings, tmp_path: Path) -> None:
    no_key = settings.model_copy(update={"backup_key": None})
    with pytest.raises(BackupError, match="BACKUP_KEY is not set"):
        create_backup(tmp_path / "x.backup", no_key)
    with pytest.raises(BackupError, match="no backup file"):
        restore_backup(tmp_path / "missing.backup", settings)


# --- Weekly schedule ---


def test_is_due(tmp_path: Path) -> None:
    path = tmp_path / LATEST_NAME
    week = dt.timedelta(days=7)
    now = dt.datetime(2026, 12, 24, 12, tzinfo=dt.UTC)
    assert is_due(path, week, now)
    path.write_bytes(b"x")
    for age_days, due in ((0, False), (6.9, False), (7, True), (30, True)):
        ts = (now - dt.timedelta(days=age_days)).timestamp()
        os.utime(path, (ts, ts))
        assert is_due(path, week, now) is due


@pytest.fixture
def env_settings(
    monkeypatch: pytest.MonkeyPatch, age_key: str, tmp_path: Path
) -> Iterator[Settings]:
    monkeypatch.setenv("BACKUP_KEY", age_key)
    monkeypatch.setenv("BACKUP_PATH", str(tmp_path / "backups"))
    get_settings.cache_clear()
    yield get_settings()
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.mark.usefixtures("clean_state")
def test_scheduled_backup_runs_only_when_due(env_settings: Settings) -> None:
    dest = env_settings.backup_path / LATEST_NAME
    assert tasks.run_scheduled() is True
    assert dest.is_file()
    assert tasks.run_scheduled() is False  # made just now
    week_ago = (dt.datetime.now(dt.UTC) - dt.timedelta(days=7, minutes=1)).timestamp()
    os.utime(dest, (week_ago, week_ago))
    assert tasks.run_scheduled() is True
    assert dest.stat().st_mtime > week_ago


def test_scheduled_backup_without_key_does_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("BACKUP_KEY", raising=False)
    monkeypatch.setenv("BACKUP_PATH", str(tmp_path))
    get_settings.cache_clear()
    try:
        assert tasks.run_scheduled() is False
        assert list(tmp_path.iterdir()) == []
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_beat_schedules_the_backup_hourly() -> None:
    from app.worker import celery_app

    entry = celery_app.conf.beat_schedule["backup"]
    assert entry["task"] == tasks.TASK_NAME
    assert entry["options"]["queue"] == "maintenance"
    assert tasks.TASK_NAME in celery_app.tasks


# --- CLI and settings ---


@pytest.mark.usefixtures("clean_state")
def test_cli_create_and_unconfirmed_restore(
    env_settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["create"]) == 0
    assert (env_settings.backup_path / LATEST_NAME).is_file()
    assert "Backup written" in capsys.readouterr().out

    monkeypatch.setattr("builtins.input", lambda _prompt: "no")
    assert cli.main(["restore"]) == 2
    assert "Not restored" in capsys.readouterr().out


def test_backup_key_must_be_an_age_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BACKUP_KEY", "not-a-key")
    get_settings.cache_clear()
    try:
        with pytest.raises(SettingsError, match="BACKUP_KEY"):
            get_settings()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()

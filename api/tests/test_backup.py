"""Backups and restore (S-33.3, S-36.9): round trip, refusals, a restore that fails partway,
keeping several backups, the schedule and the CLI.

Real pg_dump, pg_restore and age run against the test server. Restores go to a separate database
(`invoice360_restore_test`) and a temp storage folder, never the session's test database.
"""

import datetime as dt
import io
import os
import subprocess
import tarfile
import uuid
from collections.abc import Callable, Iterator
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
    LEGACY_NAME,
    BackupError,
    Manifest,
    backup_name,
    create_backup,
    dated_backups,
    is_due,
    key_fingerprint,
    latest_backup,
    make_backup,
    prune_backups,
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


def _databases_like(prefix: str) -> list[str]:
    """Databases named `prefix` or starting with `prefix_` (a restore's new or previous one)."""
    with connect(superuser_url(get_settings(), "postgres")) as conn:
        rows = conn.execute(
            "SELECT datname FROM pg_database WHERE datname = %s OR starts_with(datname, %s) "
            "ORDER BY datname",
            (prefix, f"{prefix}_"),
        ).fetchall()
    return [str(row[0]) for row in rows]


@pytest.fixture
def restore_db() -> Iterator[str]:
    yield RESTORE_DB
    with connect(superuser_url(get_settings(), "postgres")) as conn:
        for name in _databases_like(RESTORE_DB):
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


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
    dest, manifest = make_backup(settings)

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
    assert _databases_like(restore_db) == [restore_db]  # no new or previous database left


@pytest.mark.usefixtures("clean_state")
def test_each_backup_is_a_new_dated_file_and_skips_hidden_files(settings: Settings) -> None:
    (TEST_STORAGE_PATH / "u1").mkdir()
    (TEST_STORAGE_PATH / "u1" / "a.pdf").write_bytes(b"a")
    (TEST_STORAGE_PATH / "u1" / ".upload-tmp").write_bytes(b"partial")
    monday = dt.datetime(2027, 1, 4, 10, 30, tzinfo=dt.UTC)

    first_path, first = make_backup(settings, monday)
    (TEST_STORAGE_PATH / "u1" / "b.pdf").write_bytes(b"b")
    second_path, second = make_backup(settings, monday + dt.timedelta(days=1))

    assert (first.files, second.files) == (1, 2)
    assert first_path.name == "invoice360-20270104T103000Z.backup"
    assert sorted(p.name for p in settings.backup_path.iterdir()) == [
        "invoice360-20270104T103000Z.backup",
        "invoice360-20270105T103000Z.backup",
    ]
    assert latest_backup(settings.backup_path) == second_path


# --- Refusals: nothing is changed ---


@pytest.fixture
def made_backup(settings: Settings, clean_state: None) -> Path:
    (TEST_STORAGE_PATH / "doc.pdf").write_bytes(b"%PDF-1.7 backed up")
    dest, _ = make_backup(settings)
    return dest


def _assert_untouched(restore_root: Path) -> None:
    assert [p.name for p in restore_root.iterdir()] == ["keep.pdf"]
    assert _databases_like(RESTORE_DB) == []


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


# --- A restore over live data (S-36.9, REVIEW M16) ---


@pytest.fixture
def live_then_newer_backup(
    db: Session, settings: Settings, restore_db: str, restore_root: Path
) -> tuple[Path, Manifest]:
    """`restore_db` and `restore_root` hold backup A, as a running app would. Returns backup B,
    made after one more user and file were added."""
    make_user(db, email="asha@example.com", name="Asha")
    (TEST_STORAGE_PATH / "a.pdf").write_bytes(b"%PDF-1.7 a")
    first = settings.backup_path / "a.backup"
    create_backup(first, settings)
    restore_backup(first, settings, database=restore_db, storage_root=restore_root)

    make_user(db, email="ben@example.com", name="Ben")
    (TEST_STORAGE_PATH / "b.pdf").write_bytes(b"%PDF-1.7 b")
    second = settings.backup_path / "b.backup"
    return second, create_backup(second, settings)


def _fail_on_call(monkeypatch: pytest.MonkeyPatch, name: str, call: int) -> None:
    """Make `backup.<name>` raise on its `call`-th call; the calls before it run as usual."""
    real = getattr(backup, name)
    calls = 0

    def failing(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls == call:
            raise BackupError(f"{name} failed (test)")
        return real(*args, **kwargs)

    monkeypatch.setattr(backup, name, failing)


def _fail_pg_restore(monkeypatch: pytest.MonkeyPatch) -> None:
    real = backup._run

    def run(args: list[str], env: dict[str, str], what: str) -> None:
        if args[0] == "pg_restore":
            # Load part of it for real, as a restore that stops on a full disk would.
            real([*args[:-1], "--section=pre-data", args[-1]], env, what)
            raise BackupError("pg_restore failed (test)")
        real(args, env, what)

    monkeypatch.setattr(backup, "_run", run)


FAILURES: dict[str, Callable[[pytest.MonkeyPatch], None]] = {
    "pg_restore": _fail_pg_restore,
    "migration": lambda mp: _fail_on_call(mp, "_migrate", 1),
    "revision": lambda mp: mp.setattr(backup, "_head_revision", lambda: "not-the-head"),
    "database rename": lambda mp: _fail_on_call(mp, "_rename", 2),  # the new one into place
    "file swap": lambda mp: _fail_on_call(mp, "_move", 2),  # the first staged file
}


@pytest.mark.parametrize("stage", FAILURES)
def test_a_restore_that_fails_partway_leaves_the_live_data_as_it_was(
    stage: str,
    live_then_newer_backup: tuple[Path, Manifest],
    settings: Settings,
    restore_db: str,
    restore_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, _ = live_then_newer_backup
    rows_before = _counts(restore_db)
    files_before = _files(restore_root)
    assert rows_before["users"] == 1 and list(files_before) == ["a.pdf"]

    FAILURES[stage](monkeypatch)
    with pytest.raises(BackupError, match=r"failed|revision"):
        restore_backup(source, settings, database=restore_db, storage_root=restore_root)

    assert _counts(restore_db) == rows_before  # and it still accepts connections
    assert _files(restore_root) == files_before
    assert _databases_like(restore_db) == [restore_db]
    assert not [p for p in restore_root.iterdir() if p.name.startswith(".")]


def test_a_good_restore_swaps_in_the_new_data(
    live_then_newer_backup: tuple[Path, Manifest],
    settings: Settings,
    restore_db: str,
    restore_root: Path,
) -> None:
    source, manifest = live_then_newer_backup

    restore_backup(source, settings, database=restore_db, storage_root=restore_root)

    assert _counts(restore_db) == manifest.tables
    assert manifest.tables["users"] == 2
    assert _files(restore_root) == {"a.pdf": b"%PDF-1.7 a", "b.pdf": b"%PDF-1.7 b"}
    assert _databases_like(restore_db) == [restore_db]
    assert not [p for p in restore_root.iterdir() if p.name.startswith(".")]


# --- Keeping several backups (S-36.9) ---


def _touch_backups(folder: Path, times: list[dt.datetime]) -> None:
    folder.mkdir(exist_ok=True)
    for when in times:
        (folder / backup_name(when)).write_bytes(b"x")


def test_pruning_keeps_the_newest_of_each_day_and_week(tmp_path: Path) -> None:
    start = dt.datetime(2026, 11, 2, 3, tzinfo=dt.UTC)  # a Monday
    # Daily for 60 days, and a second backup on the newest day.
    times = [start + dt.timedelta(days=n) for n in range(60)]
    times.append(times[-1] + dt.timedelta(hours=5))
    (tmp_path / LEGACY_NAME).write_bytes(b"old single file")
    (tmp_path / "notes.txt").write_bytes(b"not a backup")
    _touch_backups(tmp_path, times)

    deleted = prune_backups(tmp_path, keep_daily=7, keep_weekly=4)

    kept = [when for when, _ in dated_backups(tmp_path)]
    newest = times[-1]
    last_7_days = [newest] + [start + dt.timedelta(days=n) for n in range(58, 52, -1)]
    # The newest of each of the 4 newest ISO weeks: the Sundays, and the newest backup itself.
    sundays = [start + dt.timedelta(days=n) for n in (55, 48, 41)]
    assert kept == sorted(set(last_7_days) | set(sundays), reverse=True)
    assert len(deleted) == len(times) - len(kept)
    assert (tmp_path / LEGACY_NAME).is_file() and (tmp_path / "notes.txt").is_file()


@pytest.mark.parametrize(("daily", "weekly", "count"), [(1, 0, 1), (3, 0, 3), (2, 2, 3)])
def test_pruning_follows_the_settings(tmp_path: Path, daily: int, weekly: int, count: int) -> None:
    start = dt.datetime(2026, 12, 1, 3, tzinfo=dt.UTC)  # Tuesday; a week ends on day 5
    _touch_backups(tmp_path, [start + dt.timedelta(days=n) for n in range(10)])

    prune_backups(tmp_path, keep_daily=daily, keep_weekly=weekly)

    kept = dated_backups(tmp_path)
    assert len(kept) == count
    assert kept[0][0] == start + dt.timedelta(days=9)  # the newest is always kept


@pytest.mark.usefixtures("clean_state")
def test_make_backup_prunes_to_the_settings(settings: Settings) -> None:
    few = settings.model_copy(update={"backup_keep_daily": 2, "backup_keep_weekly": 0})
    start = dt.datetime(2027, 1, 4, 3, tzinfo=dt.UTC)
    for day in range(4):
        make_backup(few, start + dt.timedelta(days=day))

    assert [p.name for _, p in dated_backups(few.backup_path)] == [
        backup_name(start + dt.timedelta(days=3)),
        backup_name(start + dt.timedelta(days=2)),
    ]


def test_latest_backup_includes_the_old_single_file(tmp_path: Path) -> None:
    assert latest_backup(tmp_path) is None
    legacy = tmp_path / LEGACY_NAME
    legacy.write_bytes(b"x")
    assert latest_backup(tmp_path) == legacy
    _touch_backups(tmp_path, [dt.datetime(2027, 1, 1, tzinfo=dt.UTC)])
    old = (dt.datetime.now(dt.UTC) - dt.timedelta(days=30)).timestamp()
    os.utime(legacy, (old, old))
    assert latest_backup(tmp_path) == tmp_path / backup_name(dt.datetime(2027, 1, 1, tzinfo=dt.UTC))


# --- Schedule ---


def test_is_due(tmp_path: Path) -> None:
    path = tmp_path / backup_name(dt.datetime(2026, 12, 24, tzinfo=dt.UTC))
    week = dt.timedelta(days=7)
    now = dt.datetime(2026, 12, 24, 12, tzinfo=dt.UTC)
    assert is_due(None, week, now)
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
def test_scheduled_backup_runs_daily_by_default(env_settings: Settings) -> None:
    assert env_settings.backup_interval_days == 1
    assert tasks.run_scheduled() is True
    assert len(dated_backups(env_settings.backup_path)) == 1
    assert tasks.run_scheduled() is False  # made just now
    tomorrow = dt.datetime.now(dt.UTC) + dt.timedelta(days=1, minutes=1)
    assert tasks.run_scheduled(tomorrow) is True
    newest, _ = dated_backups(env_settings.backup_path)[0]
    assert newest.date() == tomorrow.date()
    assert len(dated_backups(env_settings.backup_path)) == 2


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
    assert cli.main(["restore", "--yes"]) == 1
    assert "no backup in BACKUP_DIR" in capsys.readouterr().err

    assert cli.main(["create"]) == 0
    [(_, made)] = dated_backups(env_settings.backup_path)
    assert f"Backup written to BACKUP_DIR/{made.name}" in capsys.readouterr().out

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

"""Backups and restore (S-33.3, S-36.9, architecture §15, docs/setup/backup.md).

Each backup is its own file in BACKUP_DIR, named for when it was made
(`invoice360-20270102T103000Z.backup`, UTC). After each new one, older files are pruned: the newest
of each of the last BACKUP_KEEP_DAILY days and of each of the last BACKUP_KEEP_WEEKLY ISO weeks are
kept, the rest deleted. Only dated names are pruned; a file from before S-36.9
(`invoice360-latest.backup`) is never deleted, and still counts as a backup. Each file is a tar
stream encrypted with age to the public key of BACKUP_KEY, holding:

- `database.dump`: `pg_dump --format=custom` of the app database, taken as the Postgres superuser.
- `files/…`: every stored file (STORAGE_PATH), with the same paths. Hidden names (`.upload-…` temp
  files) are left out.
- `manifest.json`, last: the format, when it was made, the Alembic revision, the row count of each
  table and the file count, all from the same moment as the dump, and a fingerprint of
  APP_ENCRYPTION_KEY (a hash, never the key).

A new file is written under a hidden name and renamed only when it is complete, so a failed backup
leaves no half file.

Restore reads the whole file first: the dump and the manifest into a temp folder, the files into a
hidden staging folder inside STORAGE_PATH. It stops before changing anything if the file can't be
decrypted, holds anything but those entries, or was made with another APP_ENCRYPTION_KEY (stored
Google tokens and statement passwords could not be read). Then it loads the dump into a new
database beside the live one (REVIEW M16), sets up the roles, checks every table's row count
against the manifest, migrates it to head and checks its revision. Only then does it rename the
live database aside and the new one into its place, and swap the staged files in for the current
ones. Any failure before that drops the new database; a failure during the swap puts the old
database and files back. The old ones are deleted only once both swaps are done.

Backups and restores take one Redis lock, so `make backup` and the scheduled job
(`app.backup.tasks`) never run at once. Logs name counts and sizes, never contents or keys.
"""

import datetime as dt
import hashlib
import io
import json
import logging
import os
import shutil
import subprocess
import tarfile
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import IO

import psycopg
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from psycopg import sql
from sqlalchemy.engine import URL

from app.config import Settings, get_settings, parse_database_url
from app.db_roles import connect, setup, superuser_url

log = logging.getLogger(__name__)

# Before S-36.9 there was one backup file, replaced each time. Still read, never pruned.
LEGACY_NAME = "invoice360-latest.backup"
BACKUP_PREFIX = "invoice360-"
BACKUP_SUFFIX = ".backup"
STAMP_FORMAT = "%Y%m%dT%H%M%SZ"
FORMAT = 1
DUMP_NAME = "database.dump"
MANIFEST_NAME = "manifest.json"
FILES_DIR = "files"
STAGING_PREFIX = ".restore-"
PREVIOUS_PREFIX = ".previous-"
LOCK_NAME = "backup:lock"
LOCK_TIMEOUT_SECONDS = 6 * 60 * 60
API_ROOT = Path(__file__).resolve().parent.parent.parent


class BackupError(RuntimeError):
    """A backup or restore could not be done. The message never contains keys or file contents."""


@dataclass(frozen=True)
class Manifest:
    format: int
    created_at: str  # ISO 8601, UTC
    alembic_revision: str | None
    key_fingerprint: str
    tables: dict[str, int]
    files: int
    file_bytes: int


def key_fingerprint(settings: Settings) -> str:
    """Short hash of APP_ENCRYPTION_KEY: tells whether two keys are the same, reveals nothing."""
    key = settings.secret("app_encryption_key").get_secret_value().encode()
    return hashlib.sha256(b"invoice360-backup:" + key).hexdigest()[:16]


def _tool(name: str) -> str:
    """Absolute path of a program installed in the api image (pg_dump, pg_restore, age, …)."""
    path = shutil.which(name)
    if path is None:
        raise BackupError(f"{name} is not installed; rebuild the api image")
    return path


def _backup_key(settings: Settings) -> str:
    if settings.backup_key is None:
        raise BackupError("BACKUP_KEY is not set; generate one with `make gen-backup-key`")
    return settings.backup_key.get_secret_value()


def _recipient(secret_key: str) -> str:
    """The public key (age1…) of an age secret key."""
    out = subprocess.run(  # noqa: S603 - fixed program and arguments, no shell
        [_tool("age-keygen"), "-y"], input=secret_key, capture_output=True, text=True, check=False
    )
    if out.returncode != 0:
        raise BackupError("BACKUP_KEY is not a valid age secret key")
    return out.stdout.strip()


def _database(settings: Settings, database: str | None) -> str:
    return database or str(parse_database_url(settings.secret("database_owner_url")).database)


def _pg_env(settings: Settings, database: str) -> dict[str, str]:
    """Environment for pg_dump and pg_restore as the superuser: the password stays off argv."""
    url = superuser_url(settings, database)
    return {
        **os.environ,
        "PGHOST": str(url.host or "localhost"),
        "PGPORT": str(url.port or 5432),
        "PGUSER": str(url.username),
        "PGPASSWORD": str(url.password or ""),
        "PGDATABASE": database,
    }


def _run(args: list[str], env: dict[str, str], what: str) -> None:
    # Fixed programs; the arguments are paths and names this module builds, and there is no shell.
    out = subprocess.run(  # noqa: S603
        [_tool(args[0]), *args[1:]], env=env, capture_output=True, text=True, check=False
    )
    if out.returncode != 0:
        # pg_dump and pg_restore errors name objects, not row data.
        log.error("%s failed: %s", what, out.stderr.strip()[-2000:])
        raise BackupError(f"{what} failed (exit {out.returncode})")


def _table_counts(conn: psycopg.Connection[tuple[object, ...]]) -> dict[str, int]:
    names = [
        str(row[0])
        for row in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        )
    ]
    counts: dict[str, int] = {}
    for name in names:
        query = sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(name))
        row = conn.execute(query).fetchone()
        counts[name] = int(row[0]) if row else 0  # type: ignore[call-overload]
    return counts


def _alembic_revision(conn: psycopg.Connection[tuple[object, ...]]) -> str | None:
    exists = conn.execute("SELECT to_regclass('public.alembic_version')").fetchone()
    if not exists or exists[0] is None:
        return None
    row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    return str(row[0]) if row else None


def _stored_files(root: Path) -> Iterator[tuple[Path, str]]:
    """(path, relative path) of every regular file under `root`, skipping hidden names (temp
    files, a restore's staging folder) and symlinks, in a stable order."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if name.startswith(".") or path.is_symlink() or not path.is_file():
                continue
            yield path, path.relative_to(root).as_posix()


@contextmanager
def backup_lock() -> Iterator[None]:
    """Hold the backup lock, or raise BackupError if a backup or restore is already running."""
    from app.redis_client import get_redis

    lock = get_redis().lock(LOCK_NAME, timeout=LOCK_TIMEOUT_SECONDS, blocking=False)
    if not lock.acquire():
        raise BackupError("another backup or restore is running")
    try:
        yield
    finally:
        lock.release()


@dataclass(frozen=True)
class BackupStatus:
    """What admins see about backups (REVIEW C1)."""

    configured: bool  # BACKUP_KEY is set
    last_backup_at: dt.datetime | None  # when the file in BACKUP_DIR was written
    overdue: (
        bool  # no backup, or older than the interval and a day: the scheduled one isn't running
    )


def backup_status(settings: Settings, now: dt.datetime | None = None) -> BackupStatus:
    last = _modified(latest_backup(settings.backup_path))
    limit = dt.timedelta(days=settings.backup_interval_days + 1)
    overdue = last is None or (now or dt.datetime.now(dt.UTC)) - last > limit
    return BackupStatus(settings.backups_configured, last, overdue)


def _modified(path: Path | None) -> dt.datetime | None:
    if path is None:
        return None
    try:
        return dt.datetime.fromtimestamp(path.stat().st_mtime, tz=dt.UTC)
    except FileNotFoundError:
        return None


def is_due(path: Path | None, interval: dt.timedelta, now: dt.datetime | None = None) -> bool:
    """Whether a new backup is due: there is none (`path` is None or gone), or it is `interval`
    old or older."""
    modified = _modified(path)
    if modified is None:
        return True
    return (now or dt.datetime.now(dt.UTC)) - modified >= interval


def backup_name(when: dt.datetime) -> str:
    """File name of a backup made at `when`: `invoice360-20270102T103000Z.backup`."""
    return f"{BACKUP_PREFIX}{when.astimezone(dt.UTC).strftime(STAMP_FORMAT)}{BACKUP_SUFFIX}"


def _stamp(name: str) -> dt.datetime | None:
    """When a dated backup was made, from its name; None for any other name."""
    if not (name.startswith(BACKUP_PREFIX) and name.endswith(BACKUP_SUFFIX)):
        return None
    try:
        when = dt.datetime.strptime(name[len(BACKUP_PREFIX) : -len(BACKUP_SUFFIX)], STAMP_FORMAT)
    except ValueError:
        return None
    return when.replace(tzinfo=dt.UTC)


def dated_backups(folder: Path) -> list[tuple[dt.datetime, Path]]:
    """Every dated backup in `folder`, newest first."""
    try:
        entries = list(folder.iterdir())
    except FileNotFoundError:
        return []
    found = [(when, p) for p in entries if (when := _stamp(p.name)) and p.is_file()]
    return sorted(found, reverse=True)


def latest_backup(folder: Path) -> Path | None:
    """The newest backup in `folder`: the newest dated one, or a pre-S-36.9 file if it is newer."""
    candidates = [path for _, path in dated_backups(folder)[:1]]
    if (folder / LEGACY_NAME).is_file():
        candidates.append(folder / LEGACY_NAME)
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def prune_backups(folder: Path, keep_daily: int, keep_weekly: int) -> list[Path]:
    """Delete dated backups beyond what is kept: the newest of each of the `keep_daily` most recent
    days that have one, and of each of the `keep_weekly` most recent ISO weeks. The newest backup
    is always kept. Returns the deleted files."""
    backups = dated_backups(folder)
    days: set[dt.date] = set()
    weeks: set[tuple[int, int]] = set()
    kept: set[Path] = {backups[0][1]} if backups else set()
    for when, path in backups:
        day = when.date()
        if day not in days and len(days) < keep_daily:
            days.add(day)
            kept.add(path)
        iso = when.isocalendar()
        week = (iso.year, iso.week)
        if week not in weeks and len(weeks) < keep_weekly:
            weeks.add(week)
            kept.add(path)
    deleted = [path for _, path in backups if path not in kept]
    for path in deleted:
        path.unlink(missing_ok=True)
    if deleted:
        log.info("old backups pruned: %d deleted, %d kept", len(deleted), len(kept))
    return deleted


def make_backup(
    settings: Settings | None = None, now: dt.datetime | None = None
) -> tuple[Path, Manifest]:
    """Write a new dated backup to BACKUP_DIR, then prune the old ones. Take `backup_lock` first."""
    settings = settings or get_settings()
    dest = settings.backup_path / backup_name(now or dt.datetime.now(dt.UTC))
    manifest = create_backup(dest, settings)
    prune_backups(settings.backup_path, settings.backup_keep_daily, settings.backup_keep_weekly)
    return dest, manifest


def create_backup(
    dest: Path,
    settings: Settings | None = None,
    *,
    database: str | None = None,
    storage_root: Path | None = None,
) -> Manifest:
    """Write the backup to `dest`, replacing the file there only once the new one is complete."""
    settings = settings or get_settings()
    recipient = _recipient(_backup_key(settings))
    database = _database(settings, database)
    storage_root = storage_root or settings.storage_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(f".{dest.name}.partial")

    with tempfile.TemporaryDirectory(prefix="invoice360-backup-") as tmp:
        dump = Path(tmp) / DUMP_NAME
        # One snapshot for the dump and the counts: the manifest describes exactly what was dumped.
        with connect(superuser_url(settings, database)) as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()
            if snapshot is None:
                raise BackupError("could not take a database snapshot")
            _run(
                ["pg_dump", "--format=custom", f"--snapshot={snapshot[0]}", f"--file={dump}"],
                _pg_env(settings, database),
                "pg_dump",
            )
            tables = _table_counts(conn)
            revision = _alembic_revision(conn)

        files = 0
        file_bytes = 0
        try:
            with partial.open("wb") as out:
                age = subprocess.Popen(  # noqa: S603 - fixed program and arguments, no shell
                    [_tool("age"), "--encrypt", "--recipient", recipient],
                    stdin=subprocess.PIPE,
                    stdout=out,
                    stderr=subprocess.PIPE,
                )
                if age.stdin is None:
                    raise BackupError("could not start age")
                try:
                    with tarfile.open(fileobj=age.stdin, mode="w|") as tar:
                        tar.add(dump, arcname=DUMP_NAME)
                        for path, rel in _stored_files(storage_root):
                            try:
                                info = tar.gettarinfo(path, arcname=f"{FILES_DIR}/{rel}")
                                with path.open("rb") as handle:
                                    tar.addfile(info, handle)
                            except FileNotFoundError:
                                continue  # deleted since it was listed
                            files += 1
                            file_bytes += info.size
                        manifest = Manifest(
                            format=FORMAT,
                            created_at=dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
                            alembic_revision=revision,
                            key_fingerprint=key_fingerprint(settings),
                            tables=tables,
                            files=files,
                            file_bytes=file_bytes,
                        )
                        _add_bytes(tar, MANIFEST_NAME, json.dumps(asdict(manifest), indent=2))
                finally:
                    age.stdin.close()
                    stderr = age.stderr.read() if age.stderr else b""
                    returncode = age.wait()
                if returncode != 0:
                    log.error("age failed: %s", stderr.decode(errors="replace").strip())
                    raise BackupError(f"encrypting the backup failed (exit {returncode})")
                out.flush()
                os.fsync(out.fileno())
            os.replace(partial, dest)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise

    log.info(
        "backup written: %d tables, %d rows, %d files, %d bytes in total",
        len(manifest.tables),
        sum(manifest.tables.values()),
        manifest.files,
        dest.stat().st_size,
    )
    return manifest


def _add_bytes(tar: tarfile.TarFile, name: str, text: str) -> None:
    data = text.encode()
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = 0o600
    info.mtime = int(dt.datetime.now(dt.UTC).timestamp())
    tar.addfile(info, io.BytesIO(data))


def _read_backup(source: Path, secret_key: str, tmp: Path, staging: Path) -> Manifest:
    """Decrypt and unpack `source`: dump and manifest into `tmp`, files into `staging`."""
    age = subprocess.Popen(  # noqa: S603 - fixed program and arguments, no shell
        [_tool("age"), "--decrypt", "--identity", "-", str(source)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if age.stdin is None or age.stdout is None or age.stderr is None:
        raise BackupError("could not start age")
    # The key goes through a pipe, never argv or a file.
    age.stdin.write(secret_key.encode() + b"\n")
    age.stdin.close()
    damaged = "could not read the backup: wrong BACKUP_KEY, or the file is damaged"
    try:
        _unpack(age.stdout, tmp, staging)
    except BaseException as exc:
        age.kill()
        if isinstance(exc, (tarfile.TarError, EOFError, OSError)):
            raise BackupError(damaged) from exc
        raise
    finally:
        age.stdout.close()
        stderr = age.stderr.read()
        age.stderr.close()
        returncode = age.wait()
    if returncode != 0:
        # age names the problem (no matching identity, bad header, …), never the key or content.
        log.error("age failed: %s", stderr.decode(errors="replace").strip())
        raise BackupError(damaged)

    manifest_path = tmp / MANIFEST_NAME
    if not manifest_path.is_file() or not (tmp / DUMP_NAME).is_file():
        raise BackupError("the backup is incomplete: no database dump or manifest")
    try:
        manifest = Manifest(**json.loads(manifest_path.read_text()))
    except (ValueError, TypeError) as exc:
        raise BackupError("the backup's manifest can't be read") from exc
    if manifest.format != FORMAT:
        raise BackupError(f"unknown backup format {manifest.format}")
    return manifest


def _unpack(stream: IO[bytes], tmp: Path, staging: Path) -> None:
    with tarfile.open(fileobj=stream, mode="r|") as tar:
        for member in tar:
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts:
                raise BackupError("the backup holds an unsafe path")
            if member.name in (DUMP_NAME, MANIFEST_NAME) and member.isfile():
                tar.extract(member, tmp, filter="data")
            elif name.parts[0] == FILES_DIR and len(name.parts) > 1 and member.isfile():
                member.name = PurePosixPath(*name.parts[1:]).as_posix()
                tar.extract(member, staging, filter="data")
            elif name.parts[0] == FILES_DIR and member.isdir():
                continue
            else:
                raise BackupError("the backup holds an unexpected entry")


def _maintenance(settings: Settings) -> psycopg.Connection[tuple[object, ...]]:
    return connect(superuser_url(settings, "postgres"))


def _database_exists(conn: psycopg.Connection[tuple[object, ...]], name: str) -> bool:
    found = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
    return found is not None


def _drop_database(settings: Settings, name: str) -> None:
    with _maintenance(settings) as conn:
        drop = sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)")
        conn.execute(drop.format(sql.Identifier(name)))


def _close_connections(conn: psycopg.Connection[tuple[object, ...]], name: str) -> None:
    """Refuse new connections to `name` and end the open ones, so it can be renamed."""
    conn.execute(
        sql.SQL("ALTER DATABASE {} WITH ALLOW_CONNECTIONS false").format(sql.Identifier(name))
    )
    conn.execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        "WHERE datname = %s AND pid <> pg_backend_pid()",
        (name,),
    )


def _rename(conn: psycopg.Connection[tuple[object, ...]], old: str, new: str) -> None:
    conn.execute(
        sql.SQL("ALTER DATABASE {} RENAME TO {}").format(sql.Identifier(old), sql.Identifier(new))
    )


def _allow_connections(conn: psycopg.Connection[tuple[object, ...]], name: str) -> None:
    conn.execute(
        sql.SQL("ALTER DATABASE {} WITH ALLOW_CONNECTIONS true").format(sql.Identifier(name))
    )


def _swap_databases(settings: Settings, live: str, new: str, previous: str) -> bool:
    """Rename `live` to `previous` and `new` to `live`. On failure both names are as before.
    Returns whether there was a live database (a fresh stack may have none)."""
    with _maintenance(settings) as conn:
        had_live = _database_exists(conn, live)
        if had_live:
            _close_connections(conn, live)
        try:
            _close_connections(conn, new)
            if had_live:
                _rename(conn, live, previous)
            try:
                _rename(conn, new, live)
            except BaseException:
                if had_live:
                    _rename(conn, previous, live)
                raise
            _allow_connections(conn, live)
        except BaseException:
            if had_live:
                _allow_connections(conn, live)
            raise
    return had_live


def _unswap_databases(settings: Settings, live: str, new: str, previous: str) -> None:
    """Undo `_swap_databases`: the restored database back to `new`, `previous` back to `live`."""
    with _maintenance(settings) as conn:
        _close_connections(conn, live)
        _rename(conn, live, new)
        _rename(conn, previous, live)
        _allow_connections(conn, live)


def _head_revision() -> str | None:
    return ScriptDirectory.from_config(Config(str(API_ROOT / "alembic.ini"))).get_current_head()


def _migrate(settings: Settings, database: str) -> None:
    owner: URL = parse_database_url(settings.secret("database_owner_url")).set(database=database)
    cfg = Config(str(API_ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = owner.render_as_string(hide_password=False)
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")


def _move(src: Path, dest: Path) -> None:
    os.replace(src, dest)


def _visible(folder: Path) -> list[Path]:
    return [child for child in folder.iterdir() if not child.name.startswith(".")]


def _swap_files(storage_root: Path, staging: Path, previous: Path) -> None:
    """Move what is in `storage_root` (but hidden names) into `previous`, then the staged files into
    `storage_root`. On failure everything is moved back where it was."""
    previous.mkdir()
    try:
        for child in _visible(storage_root):
            _move(child, previous / child.name)
        for child in _visible(staging):
            _move(child, storage_root / child.name)
    except BaseException:
        for child in _visible(storage_root):
            os.replace(child, staging / child.name)
        for child in _visible(previous):
            os.replace(child, storage_root / child.name)
        previous.rmdir()
        raise


def _load(settings: Settings, database: str, dump: Path, manifest: Manifest) -> None:
    """Create `database`, load the dump into it, check the row counts and migrate it to head."""
    with _maintenance(settings) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
    setup(settings, database)
    _run(
        [
            "pg_restore",
            "--exit-on-error",
            "--single-transaction",
            f"--dbname={database}",
            str(dump),
        ],
        _pg_env(settings, database),
        "pg_restore",
    )
    setup(settings, database)
    with connect(superuser_url(settings, database)) as conn:
        restored = _table_counts(conn)
    if restored != manifest.tables:
        wrong = sorted(
            name
            for name in manifest.tables.keys() | restored.keys()
            if manifest.tables.get(name) != restored.get(name)
        )
        raise BackupError(f"row counts differ from the backup in: {', '.join(wrong)}")
    _migrate(settings, database)
    with connect(superuser_url(settings, database)) as conn:
        revision = _alembic_revision(conn)
    if revision != _head_revision():
        raise BackupError(f"the restored database is at revision {revision}, not the code's head")


def restore_backup(
    source: Path,
    settings: Settings | None = None,
    *,
    database: str | None = None,
    storage_root: Path | None = None,
) -> Manifest:
    """Replace the database and stored files with the backup in `source`. The live ones are
    changed only once the backup has been loaded and checked, and are kept if anything fails."""
    settings = settings or get_settings()
    secret_key = _backup_key(settings)
    if not source.is_file():
        raise BackupError(f"no backup file at {source}")
    database = _database(settings, database)
    storage_root = storage_root or settings.storage_path
    storage_root.mkdir(parents=True, exist_ok=True)
    suffix = uuid.uuid4().hex[:12]
    new_db = f"{database}_restore_{suffix}"
    old_db = f"{database}_previous_{suffix}"
    staging = storage_root / f"{STAGING_PREFIX}{suffix}"
    previous_files = storage_root / f"{PREVIOUS_PREFIX}{suffix}"
    staging.mkdir()
    try:
        with tempfile.TemporaryDirectory(prefix="invoice360-restore-") as tmp_name:
            tmp = Path(tmp_name)
            manifest = _read_backup(source, secret_key, tmp, staging)
            if manifest.key_fingerprint != key_fingerprint(settings):
                raise BackupError(
                    "this backup was made with a different APP_ENCRYPTION_KEY: put that key in "
                    ".env first, or stored Google tokens and statement passwords can't be read"
                )
            staged = sum(1 for _ in _stored_files(staging))
            if staged != manifest.files:
                raise BackupError(f"the backup holds {staged} files, its manifest {manifest.files}")

            # Loaded and checked beside the live database, which is not touched yet.
            try:
                _load(settings, new_db, tmp / DUMP_NAME, manifest)
                had_live = _swap_databases(settings, database, new_db, old_db)
            except BaseException:
                _drop_database(settings, new_db)
                raise
            try:
                _swap_files(storage_root, staging, previous_files)
            except BaseException:
                if had_live:
                    _unswap_databases(settings, database, new_db, old_db)
                    _drop_database(settings, new_db)
                else:
                    _drop_database(settings, database)
                raise
            # Both swaps are done: the old data can go.
            if had_live:
                _drop_database(settings, old_db)
            shutil.rmtree(previous_files, ignore_errors=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    log.info(
        "backup restored: %d tables, %d rows, %d files (made %s)",
        len(manifest.tables),
        sum(manifest.tables.values()),
        manifest.files,
        manifest.created_at,
    )
    return manifest

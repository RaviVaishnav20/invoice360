"""Admins see when there is no backup (REVIEW C1).

Without BACKUP_KEY the scheduled backup did nothing but write an info line, so nobody noticed
that the only copy of the data was the Docker volume. `GET /admin/backup` says whether backups are
set up and when the last one was made, and the admin console warns when there is none or it is
overdue (`backup_interval_days` plus a day).
"""

import datetime as dt
import logging
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.backup import LEGACY_NAME, backup_name
from app.backup.tasks import run_scheduled
from app.config import get_settings
from app.models import User, UserRole
from tests.helpers import make_user, signed_in
from tests.test_backup import _age_key


@pytest.fixture
def admin(db: Session) -> User:
    return make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)


@pytest.fixture
def admin_client(admin: User) -> Iterator[TestClient]:
    with signed_in(admin.email) as c:
        yield c


@pytest.fixture
def backups(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    folder = tmp_path / "backups"
    folder.mkdir()
    monkeypatch.setenv("BACKUP_PATH", str(folder))
    monkeypatch.delenv("BACKUP_KEY", raising=False)
    monkeypatch.delenv("BACKUP_KEY_SET", raising=False)
    get_settings.cache_clear()
    yield folder
    monkeypatch.undo()
    get_settings.cache_clear()


def with_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BACKUP_KEY", _age_key())
    get_settings.cache_clear()


def backup_made(folder: Path, days_ago: float) -> dt.datetime:
    when = dt.datetime.now(dt.UTC) - dt.timedelta(days=days_ago)
    path = folder / backup_name(when)
    path.write_bytes(b"backup")
    os.utime(path, (when.timestamp(), when.timestamp()))
    return when


def test_no_backup_key_is_reported(admin_client: TestClient, backups: Path) -> None:
    response = admin_client.get("/admin/backup")
    assert response.status_code == 200
    assert response.json() == {"configured": False, "last_backup_at": None, "overdue": True}


def test_an_api_without_the_key_sees_it_is_set_in_env(
    admin_client: TestClient, backups: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # S-36.8: the API isn't given BACKUP_KEY; infra/settings-env.sh tells it one is set.
    monkeypatch.setenv("BACKUP_KEY_SET", "true")
    get_settings.cache_clear()
    assert admin_client.get("/admin/backup").json()["configured"] is True


def test_a_key_without_a_backup_yet_is_overdue(
    admin_client: TestClient, backups: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_key(monkeypatch)
    assert admin_client.get("/admin/backup").json() == {
        "configured": True,
        "last_backup_at": None,
        "overdue": True,
    }


# Daily backups (S-36.9): overdue after the interval and a day.
@pytest.mark.parametrize(("days_ago", "overdue"), [(0.5, False), (1.5, False), (2.5, True)])
def test_the_last_backup_and_whether_it_is_overdue(
    admin_client: TestClient,
    backups: Path,
    monkeypatch: pytest.MonkeyPatch,
    days_ago: float,
    overdue: bool,
) -> None:
    with_key(monkeypatch)
    when = backup_made(backups, days_ago)

    body = admin_client.get("/admin/backup").json()

    assert body["configured"] is True
    assert body["overdue"] is overdue
    assert abs(dt.datetime.fromisoformat(body["last_backup_at"]) - when) < dt.timedelta(seconds=2)


def test_the_newest_of_several_backups_counts(
    admin_client: TestClient, backups: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_key(monkeypatch)
    backup_made(backups, 10)
    newest = backup_made(backups, 0.5)
    (backups / LEGACY_NAME).write_bytes(b"old")
    old = (dt.datetime.now(dt.UTC) - dt.timedelta(days=30)).timestamp()
    os.utime(backups / LEGACY_NAME, (old, old))

    body = admin_client.get("/admin/backup").json()

    assert body["overdue"] is False
    assert abs(dt.datetime.fromisoformat(body["last_backup_at"]) - newest) < dt.timedelta(seconds=2)


def test_only_admins_see_it(db: Session, backups: Path) -> None:
    make_user(db)
    with signed_in("asha@example.com") as client:
        assert client.get("/admin/backup").status_code == 403


def test_a_skipped_scheduled_backup_is_a_warning(
    backups: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="app.backup.tasks"):
        assert run_scheduled() is False
    assert [r.levelno for r in caplog.records] == [logging.WARNING]
    assert "BACKUP_KEY" in caplog.records[0].getMessage()

"""The scheduled backup (S-33.3).

`scheduled_backup` (Celery task `backup.scheduled`, `maintenance` queue) runs every hour from beat
(`app.worker`). It makes a backup only when the file in BACKUP_DIR is missing or at least
BACKUP_INTERVAL_DAYS old (7 by default), so a laptop that was asleep or off at any fixed time still
gets its weekly backup the next hour it is up. It replaces the same file each time. Without
BACKUP_KEY it does nothing.
"""

import datetime as dt
import logging

from app.backup import LATEST_NAME, BackupError, backup_lock, create_backup, is_due
from app.config import get_settings
from app.worker import celery_app

log = logging.getLogger(__name__)

TASK_NAME = "backup.scheduled"  # scheduled in `app.worker` (beat_schedule)


def run_scheduled(now: dt.datetime | None = None) -> bool:
    """Make the backup if one is due. Returns whether one was made."""
    settings = get_settings()
    if settings.backup_key is None:
        # A warning (REVIEW C1): without a key the only copy of the data is the Docker volume.
        log.warning("scheduled backup skipped: BACKUP_KEY is not set (docs/setup/backup.md)")
        return False
    dest = settings.backup_path / LATEST_NAME
    if not is_due(dest, dt.timedelta(days=settings.backup_interval_days), now):
        return False
    try:
        with backup_lock():
            create_backup(dest, settings)
    except BackupError as exc:
        log.error("scheduled backup failed: %s", exc)
        return False
    return True


@celery_app.task(name=TASK_NAME)
def scheduled_backup() -> bool:
    return run_scheduled()

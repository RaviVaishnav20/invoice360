"""The scheduled backup (S-33.3, S-36.9).

`scheduled_backup` (Celery task `backup.scheduled`, `maintenance` queue) runs every hour from beat
(`app.worker`). It makes a backup only when BACKUP_DIR has none or the newest is at least
BACKUP_INTERVAL_DAYS old (1 by default), so a laptop that was asleep or off at any fixed time still
gets its backup the next hour it is up. Each backup is a new file; the old ones are then pruned to
BACKUP_KEEP_DAILY and BACKUP_KEEP_WEEKLY. Without BACKUP_KEY it does nothing.
"""

import datetime as dt
import logging

from app.backup import BackupError, backup_lock, is_due, latest_backup, make_backup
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
    last = latest_backup(settings.backup_path)
    if not is_due(last, dt.timedelta(days=settings.backup_interval_days), now):
        return False
    try:
        with backup_lock():
            make_backup(settings, now)
    except BackupError as exc:
        log.error("scheduled backup failed: %s", exc)
        return False
    return True


@celery_app.task(name=TASK_NAME)
def scheduled_backup() -> bool:
    return run_scheduled()

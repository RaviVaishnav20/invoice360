"""The hourly Google token check (S-30.3): Celery task `google.check_tokens` on the `maintenance`
queue, scheduled in `app.worker` (beat_schedule). See `app.google.service.check_all`."""

from app.google.oauth import UrllibHttp
from app.google.service import check_all
from app.worker import celery_app

QUEUE = "maintenance"
TASK_NAME = "google.check_tokens"  # scheduled in `app.worker` (beat_schedule)


@celery_app.task(name=TASK_NAME)
def check_tokens() -> None:
    check_all(UrllibHttp())

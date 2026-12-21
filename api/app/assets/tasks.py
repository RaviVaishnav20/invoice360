"""The daily reminder job (S-20.3): Celery task `assets.send_reminders` on the `maintenance` queue,
scheduled in `app.worker` (beat_schedule). See `app.assets.reminders`."""

from app.assets.reminders import remind_all
from app.worker import celery_app

QUEUE = "maintenance"
TASK_NAME = "assets.send_reminders"  # scheduled in `app.worker` (beat_schedule)


@celery_app.task(name=TASK_NAME)
def send_reminders() -> None:
    remind_all()

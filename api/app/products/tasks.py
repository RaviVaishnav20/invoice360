"""The nightly recurring-purchase job (S-19.2): Celery task `products.detect_recurring` on the
`maintenance` queue, scheduled in `app.worker` (beat_schedule). See `app.products.recurring`."""

from app.products.recurring import detect_all
from app.worker import celery_app

QUEUE = "maintenance"
TASK_NAME = "products.detect_recurring"  # scheduled in `app.worker` (beat_schedule)


@celery_app.task(name=TASK_NAME)
def detect_recurring() -> None:
    detect_all()

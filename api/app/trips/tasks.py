"""The nightly trip grouping (S-22.3): Celery task `trips.group` on the `maintenance` queue,
scheduled in `app.worker` (beat_schedule). It catches what no document event does, such as an
edited date or a changed exchange rate. See `app.trips.grouping`. The user's flights are worked
out again after it, for the same reason (S-34.20, `app.flights.sync`)."""

from app.flights.sync import resync_all
from app.trips.grouping import regroup_all
from app.worker import celery_app

QUEUE = "maintenance"
TASK_NAME = "trips.group"  # scheduled in `app.worker` (beat_schedule)


@celery_app.task(name=TASK_NAME)
def group_trips() -> None:
    regroup_all()
    resync_all()

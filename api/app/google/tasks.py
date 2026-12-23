"""Google's Celery tasks.

- `google.check_tokens` (S-30.3): the hourly token check on the `maintenance` queue, scheduled in
  `app.worker` (beat_schedule). See `app.google.service.check_all`.
- `google.fetch_page` (S-31.1): fetch the next page of a Gmail review session, on the `pipeline`
  queue. See `app.google.review.fetch_page`.
"""

import logging
import uuid

from app.google.oauth import Http, UrllibHttp
from app.google.review import fetch_page
from app.google.service import check_all
from app.redis_client import get_redis
from app.worker import celery_app

log = logging.getLogger(__name__)

QUEUE = "maintenance"
TASK_NAME = "google.check_tokens"  # scheduled in `app.worker` (beat_schedule)
FETCH_PAGE_QUEUE = "pipeline"
FETCH_PAGE_TASK = "google.fetch_page"


def make_http() -> Http:
    """How the tasks reach Google. Tests replace it; nothing else calls Google."""
    return UrllibHttp()


@celery_app.task(name=TASK_NAME)
def check_tokens() -> None:
    check_all(make_http())


@celery_app.task(name=FETCH_PAGE_TASK)
def fetch_page_task(user_id: str, session_id: str) -> None:
    fetch_page(uuid.UUID(user_id), uuid.UUID(session_id), make_http(), get_redis())


def queue_fetch_page(user_id: uuid.UUID, session_id: uuid.UUID) -> bool:
    """Queue the fetch of a session's next page. False when it couldn't be queued; the session
    stays `loading` and can be asked for again once stale (`review.STALE_AFTER`)."""
    try:
        fetch_page_task.apply_async(args=(str(user_id), str(session_id)), queue=FETCH_PAGE_QUEUE)
    except Exception as exc:  # noqa: BLE001 - the session is already saved
        log.error("could not queue Gmail page of %s (%s)", session_id, type(exc).__name__)
        return False
    return True

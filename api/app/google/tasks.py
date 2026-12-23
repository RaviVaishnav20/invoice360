"""Google's Celery tasks.

- `google.check_tokens` (S-30.3): the hourly token check on the `maintenance` queue, scheduled in
  `app.worker` (beat_schedule). See `app.google.service.check_all`.
- `google.fetch_page` (S-31.1): fetch the next page of a Gmail review session, on the `pipeline`
  queue. See `app.google.review.fetch_page`. A saved page queues its quick read.
- `google.label_page` (S-31.2): the AI quick read and default ticks of a saved page, on the `llm`
  queue. See `app.google.label.label_page`.
"""

import logging
import uuid

from app.google.label import label_page, mark_failed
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
LABEL_PAGE_QUEUE = "llm"
LABEL_PAGE_TASK = "google.label_page"


def make_http() -> Http:
    """How the tasks reach Google. Tests replace it; nothing else calls Google."""
    return UrllibHttp()


@celery_app.task(name=TASK_NAME)
def check_tokens() -> None:
    check_all(make_http())


@celery_app.task(name=FETCH_PAGE_TASK)
def fetch_page_task(user_id: str, session_id: str) -> None:
    user, session = uuid.UUID(user_id), uuid.UUID(session_id)
    page = fetch_page(user, session, make_http(), get_redis())
    if page is not None:
        queue_label_page(user, session, page)


@celery_app.task(name=LABEL_PAGE_TASK)
def label_page_task(user_id: str, session_id: str, page: int) -> None:
    user, session = uuid.UUID(user_id), uuid.UUID(session_id)
    try:
        label_page(user, session, page)
    except Exception:  # the page must not stay `pending`
        log.exception("Gmail quick read failed: session=%s page=%d", session, page)
        mark_failed(user, session, page)


def queue_fetch_page(user_id: uuid.UUID, session_id: uuid.UUID) -> bool:
    """Queue the fetch of a session's next page. False when it couldn't be queued; the session
    stays `loading` and can be asked for again once stale (`review.STALE_AFTER`)."""
    try:
        fetch_page_task.apply_async(args=(str(user_id), str(session_id)), queue=FETCH_PAGE_QUEUE)
    except Exception as exc:  # noqa: BLE001 - the session is already saved
        log.error("could not queue Gmail page of %s (%s)", session_id, type(exc).__name__)
        return False
    return True


def queue_label_page(user_id: uuid.UUID, session_id: uuid.UUID, page: int) -> None:
    """Queue the quick read of a saved page; if it can't be queued the page is marked `failed`,
    and stays usable without labels."""
    try:
        label_page_task.apply_async(
            args=(str(user_id), str(session_id), page), queue=LABEL_PAGE_QUEUE
        )
    except Exception as exc:  # noqa: BLE001 - the page is already saved
        log.error("could not queue Gmail quick read of %s (%s)", session_id, type(exc).__name__)
        mark_failed(user_id, session_id, page)

"""Google's Celery tasks.

- `google.check_tokens` (S-30.3): the hourly token check on the `maintenance` queue, scheduled in
  `app.worker` (beat_schedule). See `app.google.service.check_all`.
- `google.fetch_page` (S-31.1): fetch the next page of a Gmail review session, on the `pipeline`
  queue. See `app.google.review.fetch_page`. A saved page queues its quick read.
- `google.label_page` (S-31.2): the AI quick read and default ticks of a saved page, on the `llm`
  queue. See `app.google.label.label_page`. Once it's done, the page after the one in view loads
  ahead (S-31.5, `app.google.review.keep_ahead`).
  Statements from always-process senders that it decided `processed` have their import queued
  (S-32.2, `app.google.sender_rules.auto_process`).
- `google.import_messages` (S-32.1): turn emails just decided `processed` into documents, on the
  `pipeline` queue. See `app.google.importing`.
- `google.sync` (S-32.3): every 5 minutes on the `maintenance` queue (beat), queue
  `google.sync_account` on the `pipeline` queue for each connected account. A run that saved new
  emails queues their quick read. See `app.google.sync`. Each run also queues again the
  account's failed and lost imports (REVIEW H3, `importing.retry_failed`).
"""

import logging
import uuid

from app.google import importing, sync
from app.google.label import label_page, mark_failed
from app.google.oauth import Http, UrllibHttp
from app.google.review import fetch_page, keep_ahead
from app.google.service import check_all
from app.redis_client import get_redis
from app.storage import get_storage
from app.worker import celery_app

log = logging.getLogger(__name__)

QUEUE = "maintenance"
TASK_NAME = "google.check_tokens"  # scheduled in `app.worker` (beat_schedule)
FETCH_PAGE_QUEUE = "pipeline"
FETCH_PAGE_TASK = "google.fetch_page"
LABEL_PAGE_QUEUE = "llm"
LABEL_PAGE_TASK = "google.label_page"
IMPORT_QUEUE = "pipeline"
IMPORT_TASK = "google.import_messages"
SYNC_QUEUE = "maintenance"
SYNC_TASK = "google.sync"  # scheduled in `app.worker` (beat_schedule)
SYNC_ACCOUNT_QUEUE = "pipeline"
SYNC_ACCOUNT_TASK = "google.sync_account"
# Load the page after the one in view in the background (S-31.5). Tests about one page's fetch turn
# it off, as eager tasks would otherwise load page 2 with every search.
LOAD_AHEAD = True
# Import processed emails (S-32.1). Tests about the review screen alone turn it off, as eager tasks
# would otherwise download, store and run every processed email through the pipeline.
IMPORT_PROCESSED = True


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
    processed: list[uuid.UUID] = []
    try:
        processed = label_page(user, session, page)
    except Exception:  # the page must not stay `pending`
        log.exception("Gmail quick read failed: session=%s page=%d", session, page)
        mark_failed(user, session, page)
    queue_import(user, processed)  # always-process statements (S-32.2)
    load_ahead(user, session)


def load_ahead(user_id: uuid.UUID, session_id: uuid.UUID) -> None:
    """Load the page after the one in view in the background, when it's time (S-31.5)."""
    if not LOAD_AHEAD:
        return
    try:
        if keep_ahead(user_id, session_id):
            queue_fetch_page(user_id, session_id)
    except Exception:
        log.exception("Gmail page couldn't load ahead: session=%s", session_id)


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


@celery_app.task(name=IMPORT_TASK)
def import_messages_task(user_id: str, message_ids: list[str]) -> None:
    importing.import_messages(
        uuid.UUID(user_id),
        [uuid.UUID(m) for m in message_ids],
        make_http(),
        get_redis(),
        get_storage(),
    )


def queue_import(user_id: uuid.UUID, message_ids: list[uuid.UUID]) -> None:
    """Queue the import of emails just decided `processed`; if it can't be queued they are marked
    `failed`, with a reason to show."""
    if not message_ids or not IMPORT_PROCESSED:
        return
    try:
        import_messages_task.apply_async(
            args=(str(user_id), [str(m) for m in message_ids]), queue=IMPORT_QUEUE
        )
    except Exception as exc:  # noqa: BLE001 - the decisions are already saved
        log.error(
            "could not queue Gmail import of %d emails (%s)", len(message_ids), type(exc).__name__
        )
        importing.mark_failed(user_id, message_ids, importing.QUEUE_FAILED)


@celery_app.task(name=SYNC_TASK)
def sync_all_task() -> None:
    accounts = sync.accounts_to_sync()
    for user_id, account_id in accounts:
        try:
            sync_account_task.apply_async(
                args=(str(user_id), str(account_id)), queue=SYNC_ACCOUNT_QUEUE
            )
        except Exception as exc:  # noqa: BLE001 - the next run tries again
            log.error("could not queue Gmail sync of %s (%s)", account_id, type(exc).__name__)
    log.info("Gmail sync queued for %d accounts", len(accounts))


@celery_app.task(name=SYNC_ACCOUNT_TASK)
def sync_account_task(user_id: str, account_id: str) -> None:
    user = uuid.UUID(user_id)
    result = sync.sync_account(user, uuid.UUID(account_id), make_http(), get_redis())
    if result.page is not None and result.session_id is not None:
        queue_label_page(user, result.session_id, result.page)
    try:  # REVIEW H3: failed and lost imports of this account, tried again
        queue_import(user, importing.retry_failed(user, uuid.UUID(account_id)))
    except Exception as exc:  # noqa: BLE001 - the next sync tries again
        log.error("could not retry Gmail imports of %s (%s)", account_id, type(exc).__name__)

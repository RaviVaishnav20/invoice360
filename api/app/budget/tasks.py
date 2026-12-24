"""Background work for the AI budget (S-33.2): paused documents go on once their user is under
budget again (`app.budget.service`)."""

import logging
import uuid

from app.budget import service
from app.worker import celery_app

log = logging.getLogger(__name__)

RESUME_ALL_TASK = "budget.resume_paused"
RESUME_USER_TASK = "budget.resume_user"
QUEUE = "maintenance"


@celery_app.task(name=RESUME_ALL_TASK)
def resume_paused_task() -> int:
    return service.resume_all()


@celery_app.task(name=RESUME_USER_TASK)
def resume_user_task(user_id: str) -> int:
    return service.resume_user(uuid.UUID(user_id))


def queue_resume(user_id: uuid.UUID) -> None:
    """Check the user's paused documents soon (after a budget change). Best effort: the beat task
    checks every 10 minutes anyway."""
    try:
        resume_user_task.apply_async(args=(str(user_id),), queue=QUEUE)
    except Exception as exc:  # noqa: BLE001 - the budget change is already saved
        log.error("could not queue the resume of user %s (%s)", user_id, type(exc).__name__)

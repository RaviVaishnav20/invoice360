"""Queueing stuck documents again (REVIEW H2): Celery task `pipeline.requeue_stuck` on the
`maintenance` queue, every 15 minutes (`app.worker`, beat_schedule).

A document moves through the pipeline only while its stage's message is on the queue. If that
message is lost (the broker was down at upload, or a restart lost the queue), the document would
stay `queued`, `triage` and so on forever. This finds documents in a pipeline status that nothing
has touched for `PIPELINE_STUCK_MINUTES` and queues the stage of the status they're in: `queued`
gets `preprocess`, and a stage's own status gets that stage again, which picks up where it stopped
(a stage acts on its own status as on a message delivered again). The limit is longer than a
rate-limited stage can wait (`LLM_REQUEUE_MAX` x 5 minutes) and than Redis takes to deliver again
a message a dead worker held (one hour), so a message that was not lost after all finds the
document past its stage and does nothing.

Queueing marks the document touched, so it is queued again at most once per time limit. If the
broker still can't be reached, the mark is taken back and the next run tries again.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from app.config import get_settings
from app.db import get_sessionmaker, user_session
from app.models import Document, DocumentStatus, User, UserStatus
from app.pipeline import tasks
from app.worker import celery_app

log = logging.getLogger(__name__)

QUEUE = "maintenance"
TASK_NAME = "pipeline.requeue_stuck"  # scheduled in `app.worker` (beat_schedule)

# The stage to queue for a document stuck in each status.
STAGE_FOR: dict[str, str] = {
    DocumentStatus.QUEUED: "preprocess",
    **{stage.status: name for name, stage in tasks.STAGES.items()},
}


def _requeue_user(user_id: uuid.UUID, before: datetime) -> int:
    with user_session(user_id) as db:
        stuck = db.execute(
            select(Document.id, Document.status, Document.updated_at)
            .where(
                Document.user_id == user_id,
                Document.status.in_(STAGE_FOR.keys()),
                Document.updated_at < before,
            )
            .order_by(Document.seq)
            .with_for_update(skip_locked=True)
        ).all()
        if not stuck:
            return 0
        db.execute(
            update(Document)
            .where(Document.id.in_([d.id for d in stuck]))
            .values(updated_at=datetime.now(UTC))
        )
        db.commit()  # before queueing: the stage takes the row itself
    queued = 0
    for document_id, status, touched in stuck:
        try:
            tasks.queue_stage(STAGE_FOR[status], str(user_id), str(document_id))
        except Exception as exc:  # noqa: BLE001 - try again next run
            log.error("could not queue stuck document %s (%s)", document_id, type(exc).__name__)
            with user_session(user_id) as db:
                db.execute(
                    update(Document)
                    .where(Document.id == document_id, Document.status == status)
                    .values(updated_at=touched)
                )
                db.commit()
            continue
        queued += 1
        log.warning("queued stuck document %s again at stage %s", document_id, STAGE_FOR[status])
    return queued


def requeue_stuck() -> int:
    """Queue again every active user's documents stuck in the pipeline. Returns how many."""
    before = datetime.now(UTC) - timedelta(minutes=get_settings().pipeline_stuck_minutes)
    with get_sessionmaker()() as db:
        users = list(
            db.scalars(select(User.id).where(User.status == UserStatus.ACTIVE).order_by(User.id))
        )
    return sum(_requeue_user(user_id, before) for user_id in users)


@celery_app.task(name=TASK_NAME)
def requeue_stuck_task() -> int:
    return requeue_stuck()

"""Background merchant naming and typing after a statement row is edited (S-26.1, S-26.2).

Saving a row with a new description names its merchant and types it at once from the rules and the
caches (no AI call in the request). A statement with a row they don't know is sent here, on the
`llm` queue, for the batched AI calls: merchants first, then types and categories.

A row stays untyped, and so out of spend, when that AI call fails after its retries (REVIEW.md
M7). The hourly `statements.type_untyped` job (`maintenance` queue, `app.worker` beat_schedule)
sends every statement that still has such a row here again (S-36.5); the Overview shows how many
are waiting (`untyped`).
"""

import logging
import uuid

from sqlalchemy import select

from app.db import get_sessionmaker, user_session
from app.models import Statement, Transaction, User
from app.statements.classify import classify_statement
from app.statements.merchants import name_statement
from app.statements.reclassify import untyped
from app.worker import celery_app

log = logging.getLogger(__name__)

TASK_NAME = "statements.merchants"
RETYPE_TASK_NAME = "statements.type_untyped"  # scheduled in `app.worker` (beat_schedule)


@celery_app.task(name=TASK_NAME)
def name_merchants_task(user_id: str, statement_id: str) -> None:
    uid, sid = uuid.UUID(user_id), uuid.UUID(statement_id)
    with user_session(uid) as db:
        statement = db.scalar(select(Statement).where(Statement.id == sid))
        if statement is None:
            log.info("merchants: statement %s not found for its user", statement_id)
            return
        name_statement(db, statement, only_missing=True)
        db.commit()
        classify_statement(db, statement, only_missing=True)
        db.commit()


def queue_merchants(user_id: uuid.UUID, statement_id: uuid.UUID) -> None:
    """Queue the AI pass for a statement's rows whose merchant is only their text, or whose type
    or category isn't known. Never fails the caller."""
    try:
        name_merchants_task.apply_async(args=(str(user_id), str(statement_id)), queue="llm")
    except Exception as exc:  # noqa: BLE001 - the edit is already saved
        log.error("could not queue merchant naming of %s (%s)", statement_id, type(exc).__name__)


def untyped_statements(user_id: uuid.UUID) -> list[uuid.UUID]:
    """The user's statements with a row not typed yet."""
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(Transaction.statement_id)
                .where(Transaction.user_id == user_id, untyped())
                .distinct()
                .order_by(Transaction.statement_id)
            )
        )


@celery_app.task(name=RETYPE_TASK_NAME)
def type_untyped_task() -> int:
    """Queue the AI pass again for every statement with a row left untyped (a failed AI call).
    Returns how many statements were queued. One user's failure never stops the others."""
    with get_sessionmaker()() as db:
        user_ids = list(db.scalars(select(User.id).order_by(User.created_at)))
    queued = 0
    for user_id in user_ids:
        try:
            for statement_id in untyped_statements(user_id):
                queue_merchants(user_id, statement_id)
                queued += 1
        except Exception:  # the next user's rows still get their turn
            log.exception("could not queue the untyped rows of a user")
    if queued:
        log.info("type_untyped: %d statement(s) queued", queued)
    return queued

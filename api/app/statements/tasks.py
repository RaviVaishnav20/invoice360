"""Background merchant naming and typing after a statement row is edited (S-26.1, S-26.2).

Saving a row with a new description names its merchant and types it at once from the rules and the
caches (no AI call in the request). A statement with a row they don't know is sent here, on the
`llm` queue, for the batched AI calls: merchants first, then types and categories.
"""

import logging
import uuid

from sqlalchemy import select

from app.db import user_session
from app.models import Statement
from app.statements.classify import classify_statement
from app.statements.merchants import name_statement
from app.worker import celery_app

log = logging.getLogger(__name__)

TASK_NAME = "statements.merchants"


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

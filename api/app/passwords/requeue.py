"""Saving a password queues the "password needed" documents again (S-34.5, architecture §9.2).

When the user saves or replaces a password in Settings, every one of their documents stopped at
`password_needed` goes back to `queued` and the pipeline runs again. Preprocess tries the saved
passwords before any AI call (`app.passwords.unlock`): a document one of them opens moves on, and
one none opens stops at `password_needed` again. Neither counts as one of the user's five tries
(`documents.password_attempts` is only changed by a password the user types).

Rows are locked with `SKIP LOCKED` and only those still `password_needed` move, so a document is
never queued twice at once, even when two saves land together.
"""

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.documents.states import transition
from app.models import Document, DocumentStatus
from app.pipeline.tasks import start_pipeline

log = logging.getLogger(__name__)


def requeue_password_needed(db: Session, user_id: uuid.UUID) -> list[uuid.UUID]:
    """Queue the user's `password_needed` documents again, commit, and start their pipelines.
    Returns their ids. `db` must be scoped to the user."""
    documents = db.scalars(
        select(Document)
        .where(
            Document.user_id == user_id,
            Document.status == DocumentStatus.PASSWORD_NEEDED,
            Document.original_key.is_not(None),
        )
        .order_by(Document.created_at, Document.id)
        .with_for_update(skip_locked=True)
    ).all()
    for document in documents:
        document.rejection_reason = None
        transition(db, document, DocumentStatus.QUEUED, {"action": "password_saved"})
    db.commit()
    ids = [document.id for document in documents]
    if ids:
        log.info("passwords: queued %d password-needed documents again", len(ids))
    for document_id in ids:
        start_pipeline(user_id, document_id)
    return ids

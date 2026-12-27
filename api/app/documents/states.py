"""The document state machine (S-5.1, architecture §4.2).

Every status change goes through `transition` (or `record_initial` for a new document). It checks
the change is allowed, writes a `document_events` row, and once the caller commits, publishes the
change to the user's live channel (`GET /events`). Nothing is published if the transaction rolls
back.

Later stories add their own edges here (statement route, password given, review).
S-6.3 adds the user's fixes: replacing a file or page (→ queued) and "process anyway" (→ triage).
S-8.2 adds invoice editing: processed ↔ needs_review, as the validators decide after a save.
S-8.3 adds the review queue: "approve as is" (needs_review → processed) and an admin's
"reprocess with…" (needs_review → triage, then extraction again).
S-11.3 adds re-extraction once a generated type switches on (processed or needs_review → triage).
S-17.3 adds merging (processed or needs_review → merged, for the document whose pages were added to
the one before it) and splitting (merged → triage, to be read on its own again).
S-17.4 adds near-duplicates (processed or needs_review → duplicate) and "Not a duplicate"
(duplicate → the status it had before).
S-18.1 adds triage → unclear_image, for a screenshot that doesn't show the total.
S-21.4 adds extracting → processed, for a contract (its terms are read; there is no invoice to
validate).
S-25.1 drops triage → processed: a statement is no longer parked there, but goes on to the extract
stage, which matches its account and ends it as `processed` (extracting → processed).
S-25.3 adds extracting → needs_review, for a statement whose balance checks failed; fixing it on
the review screen moves it between needs_review and processed.
S-33.2 adds the AI budget pause: a bulk or Gmail document waiting for an AI stage (quality before
triage, triage before extract) → paused, and back to that status when its user is under budget
again (`app.budget`).
S-34.11 adds splitting: triage → split, for a document whose pages hold several bills, and a new
part starting at quality (its pages were checked as the original's), to be triaged on its own.
S-34.12 adds cropping: needs_review → split, when the user marks the receipts of a photo or page
holding several, and split → split, when they mark them again and the crops change.
S-34.21 adds needs_review → not_a_bill, when the user keeps "Other" for a file that looked like a
bill. "Read again as…" uses the edges above: → triage from processed, needs_review or not_a_bill,
→ queued from unclear_image or failed.
"""

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.models import Document, DocumentEvent, DocumentStatus
from app.redis_client import get_redis

log = logging.getLogger(__name__)

S = DocumentStatus

# Allowed changes: from → the statuses it may move to. None is a new document.
TRANSITIONS: dict[S | None, frozenset[S]] = {
    # → quality: a part cut from a document holding several bills (S-34.11).
    None: frozenset({S.QUEUED, S.DUPLICATE, S.QUALITY}),
    S.QUEUED: frozenset({S.PREPROCESSING, S.FAILED}),
    S.PREPROCESSING: frozenset({S.QUALITY, S.PASSWORD_NEEDED, S.FAILED}),
    # → paused: its user's AI budget is reached (S-33.2), before triage.
    S.QUALITY: frozenset({S.TRIAGE, S.UNCLEAR_IMAGE, S.FAILED, S.PAUSED}),
    # needs_review: several receipts in one photo or on one page.
    # split: its pages hold several bills, each cut into a part of its own (S-34.11).
    # unclear_image: a screenshot that doesn't show the total (S-18.1).
    # → paused: its user's AI budget is reached (S-33.2), before extraction.
    S.TRIAGE: frozenset(
        {S.EXTRACTING, S.NOT_A_BILL, S.NEEDS_REVIEW, S.UNCLEAR_IMAGE, S.FAILED, S.PAUSED, S.SPLIT}
    ),
    # → processed: a contract, whose terms were read instead of an invoice (S-21.4), or a
    # statement, matched to its account (S-25.1).
    # → needs_review: a statement whose balance checks failed (S-25.3).
    S.EXTRACTING: frozenset({S.VALIDATING, S.PROCESSED, S.NEEDS_REVIEW, S.FAILED}),
    S.VALIDATING: frozenset({S.PROCESSED, S.NEEDS_REVIEW, S.FAILED}),
    # → queued: the file (or one page) was replaced, or an admin retried (S-6.3, S-5.1).
    S.FAILED: frozenset({S.QUEUED}),
    S.UNCLEAR_IMAGE: frozenset({S.QUEUED}),
    S.PASSWORD_NEEDED: frozenset({S.QUEUED}),
    # → triage: "It is a bill — process anyway" goes on to extraction (S-6.3).
    S.NOT_A_BILL: frozenset({S.QUEUED, S.TRIAGE}),
    # A user saved the invoice (S-8.2): its status follows the validators run again on it.
    # → triage: an admin re-runs extraction on another provider (S-8.3).
    # → triage: also when a type of its own switched on, to read it again with it (S-11.3).
    # → merged: its pages were added to the document before it in its batch (S-17.3).
    # → duplicate: the same invoice as one uploaded earlier, in another form (S-17.4).
    # → split: its receipts were marked, and each one cropped into a part (S-34.12).
    # → not_a_bill: the user said it isn't a bill, though it looked like one (S-34.21).
    S.NEEDS_REVIEW: frozenset(
        {S.PROCESSED, S.TRIAGE, S.MERGED, S.DUPLICATE, S.SPLIT, S.NOT_A_BILL}
    ),
    # → not_a_bill: a card bill payment or own transfer read before triage v8 (S-34.26).
    S.PROCESSED: frozenset({S.NEEDS_REVIEW, S.TRIAGE, S.MERGED, S.DUPLICATE, S.NOT_A_BILL}),
    # → processed or needs_review: the user said it's not a duplicate (S-17.4).
    S.DUPLICATE: frozenset({S.PROCESSED, S.NEEDS_REVIEW}),
    # → triage: split off again, and read on its own (S-17.3).
    S.MERGED: frozenset({S.TRIAGE}),
    # → the status it was paused in, to run its AI stage after all (S-33.2).
    S.PAUSED: frozenset({S.QUALITY, S.TRIAGE}),
    # Its parts are read and fixed instead (S-34.11). → split: its receipts were marked again,
    # and the crops changed (S-34.12).
    S.SPLIT: frozenset({S.SPLIT}),
}

# Statuses a user can fix by replacing the file or a page (S-6.3).
REPLACEABLE: frozenset[S] = frozenset({S.UNCLEAR_IMAGE, S.NOT_A_BILL, S.FAILED, S.PASSWORD_NEEDED})

_PENDING_KEY = "pending_status_events"


class InvalidTransition(Exception):
    """A document was asked to move to a status it can't reach from its current one."""

    def __init__(self, document_id: uuid.UUID, from_status: str | None, to_status: str) -> None:
        super().__init__(f"document {document_id}: {from_status} → {to_status} is not allowed")
        self.document_id = document_id
        self.from_status = from_status
        self.to_status = to_status


def user_channel(user_id: uuid.UUID | str) -> str:
    """The Redis pub/sub channel carrying one user's document status changes."""
    return f"events:user:{user_id}"


def can_move(from_status: str | None, to_status: str) -> bool:
    key = S(from_status) if from_status is not None else None
    return S(to_status) in TRANSITIONS.get(key, frozenset())


def _check(document_id: uuid.UUID, from_status: str | None, to_status: str) -> None:
    if not can_move(from_status, to_status):
        log.warning(
            "invalid status transition: document=%s from=%s to=%s",
            document_id,
            from_status,
            to_status,
        )
        raise InvalidTransition(document_id, from_status, to_status)


def _add_event(
    db: Session,
    document: Document,
    from_status: str | None,
    to_status: str,
    details: dict[str, Any] | None,
) -> DocumentEvent:
    entry = DocumentEvent(
        user_id=document.user_id,
        document_id=document.id,
        from_status=from_status,
        to_status=to_status,
        details=details,
    )
    db.add(entry)
    db.info.setdefault(_PENDING_KEY, []).append(
        {
            "user_id": str(document.user_id),
            "document_id": str(document.id),
            "batch_id": str(document.batch_id) if document.batch_id else None,
            "from_status": from_status,
            "to_status": to_status,
            "at": datetime.now(UTC).isoformat(),
        }
    )
    return entry


def record_initial(
    db: Session, document: Document, details: dict[str, Any] | None = None
) -> DocumentEvent:
    """The event of a document just added with its first status (queued or duplicate, or quality
    for a part cut from another, S-34.11)."""
    _check(document.id, None, document.status)
    return _add_event(db, document, None, document.status, details)


def transition(
    db: Session,
    document: Document,
    to_status: DocumentStatus,
    details: dict[str, Any] | None = None,
) -> None:
    """Move `document` to `to_status`, or raise `InvalidTransition` (logged). Locks the row first,
    so two workers can't both move the same document. Saved with the caller's commit."""
    current = db.scalar(
        select(Document.status)
        .where(Document.id == document.id, Document.user_id == document.user_id)
        .with_for_update()
    )
    if current is None:
        raise LookupError(f"document {document.id} not found")
    _check(document.id, current, to_status)
    document.status = to_status
    log.info("document %s: %s → %s", document.id, current, to_status)
    _add_event(db, document, current, to_status, details)


def publish(payload: dict[str, Any]) -> None:
    """Send one status change to its user's channel. Live updates are best effort: a failure is
    logged, and the browser catches up when it reloads the list."""
    try:
        get_redis().publish(user_channel(payload["user_id"]), json.dumps(payload))
    except Exception:  # never fail a committed change because Redis is down
        log.exception("could not publish a document status change")


@event.listens_for(Session, "after_commit")
def _publish_pending(session: Session) -> None:
    for payload in session.info.pop(_PENDING_KEY, []):
        publish(payload)


@event.listens_for(Session, "after_rollback")
def _drop_pending(session: Session) -> None:
    session.info.pop(_PENDING_KEY, None)

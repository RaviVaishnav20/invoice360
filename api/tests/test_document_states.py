"""The document state machine (S-5.1, architecture §4.2)."""

import logging
import uuid

import pytest
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents.states import TRANSITIONS, InvalidTransition, can_move, transition
from app.models import Document, DocumentStatus, User
from tests.helpers import make_user
from tests.pipeline_helpers import Listener, events_of, make_document, status_of

S = DocumentStatus
ALLOWED = [
    (a, b)
    for a, targets in TRANSITIONS.items()
    if a is not None
    for b in sorted(targets)
    # A merged document must point at the one it was merged into: tested in test_merging.py.
    # A paused one must name the stage it waits before: tested in test_ai_budget.py.
    if S.MERGED not in (a, b) and S.PAUSED not in (a, b)
]
NOT_ALLOWED = [(a, b) for a in S for b in S if b not in TRANSITIONS.get(a, frozenset())]


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


def move(user_id: uuid.UUID, document_id: uuid.UUID, to: DocumentStatus) -> None:
    with user_session(user_id) as db:
        document = db.get(Document, document_id)
        assert document is not None
        transition(db, document, to, {"note": "test"})
        db.commit()


@pytest.mark.parametrize(("from_status", "to_status"), ALLOWED)
def test_every_allowed_transition_moves_and_writes_one_event(
    asha: User, from_status: DocumentStatus, to_status: DocumentStatus
) -> None:
    document = make_document(asha.id, from_status)
    move(asha.id, document.id, to_status)
    assert status_of(asha.id, document.id) == to_status
    [event] = events_of(asha.id, document.id)
    assert (event.from_status, event.to_status, event.details) == (
        from_status,
        to_status,
        {"note": "test"},
    )
    assert event.user_id == asha.id


@pytest.mark.parametrize(("from_status", "to_status"), NOT_ALLOWED)
def test_every_other_transition_is_refused(
    from_status: DocumentStatus, to_status: DocumentStatus
) -> None:
    assert not can_move(from_status, to_status)


def test_an_invalid_transition_raises_is_logged_and_changes_nothing(
    asha: User, caplog: pytest.LogCaptureFixture
) -> None:
    document = make_document(asha.id, S.QUEUED)
    with (
        caplog.at_level(logging.WARNING, logger="app.documents.states"),
        pytest.raises(InvalidTransition),
    ):
        move(asha.id, document.id, S.PROCESSED)
    assert status_of(asha.id, document.id) == S.QUEUED
    assert events_of(asha.id, document.id) == []
    assert f"invalid status transition: document={document.id} from=queued to=processed" in (
        caplog.text
    )


@pytest.mark.parametrize("terminal", [S.PROCESSED, S.DUPLICATE, S.NEEDS_REVIEW])
def test_finished_documents_dont_move(asha: User, terminal: DocumentStatus) -> None:
    document = make_document(asha.id, terminal)
    with pytest.raises(InvalidTransition):
        move(asha.id, document.id, S.QUEUED)


def test_the_check_uses_the_stored_status_not_a_stale_object(asha: User) -> None:
    document = make_document(asha.id, S.QUEUED)
    with user_session(asha.id) as db:
        stale = db.get(Document, document.id)
        assert stale is not None
        move(asha.id, document.id, S.PREPROCESSING)  # another worker moved it meanwhile
        with pytest.raises(InvalidTransition):
            transition(db, stale, S.PREPROCESSING)


def test_changes_are_published_only_after_commit(asha: User) -> None:
    document = make_document(asha.id, S.QUEUED)
    listener = Listener(asha.id)
    try:
        with user_session(asha.id) as db:
            loaded = db.get(Document, document.id)
            assert loaded is not None
            transition(db, loaded, S.PREPROCESSING)
            assert listener.messages(wait=0.2) == []
            db.rollback()
        assert listener.messages(wait=0.2) == []

        move(asha.id, document.id, S.PREPROCESSING)
        [message] = listener.messages()
        assert message["document_id"] == str(document.id)
        assert (message["from_status"], message["to_status"]) == ("queued", "preprocessing")
        assert message["user_id"] == str(asha.id)
    finally:
        listener.close()


def test_a_user_edit_moves_between_processed_and_needs_review(asha: User) -> None:
    """Saving an invoice (S-8.2): the status follows the validators run again."""
    document = make_document(asha.id, S.NEEDS_REVIEW)
    move(asha.id, document.id, S.PROCESSED)
    move(asha.id, document.id, S.NEEDS_REVIEW)
    assert [(e.from_status, e.to_status) for e in events_of(asha.id, document.id)] == [
        (S.NEEDS_REVIEW, S.PROCESSED),
        (S.PROCESSED, S.NEEDS_REVIEW),
    ]


def test_reprocess_moves_needs_review_back_to_triage(asha: User) -> None:
    """An admin's "reprocess with…" (S-8.3) re-runs extraction from triage."""
    document = make_document(asha.id, S.NEEDS_REVIEW)
    move(asha.id, document.id, S.TRIAGE)
    assert status_of(asha.id, document.id) == S.TRIAGE


def test_a_new_type_moves_processed_back_to_triage(asha: User) -> None:
    """A generated type switched on (S-11.3): its provisional documents are read again."""
    done = make_document(asha.id, S.PROCESSED)
    move(asha.id, done.id, S.TRIAGE)
    assert status_of(asha.id, done.id) == S.TRIAGE

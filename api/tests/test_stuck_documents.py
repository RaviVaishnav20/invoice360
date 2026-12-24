"""Documents stuck in the pipeline are queued again (REVIEW H2).

A document whose stage message was lost (the broker was down at upload, or the queue was lost in a
restart) sits in a pipeline status forever. `requeue_stuck` finds the ones untouched for
`PIPELINE_STUCK_MINUTES` and queues their stage again; stages are idempotent, so a message that
was not lost after all does nothing.
"""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.models import DocumentStatus, User
from app.pipeline import tasks
from app.pipeline.stuck import requeue_stuck
from app.pipeline.tasks import TASKS
from app.worker import celery_app
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import make_document, status_of, upload

S = DocumentStatus


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def age(user_id: uuid.UUID, document_id: uuid.UUID, minutes: int) -> None:
    """Make the document look untouched for `minutes`."""
    with user_session(user_id) as db:
        updated = db.execute(
            text(
                "UPDATE documents SET updated_at = now() - make_interval(mins => :m) WHERE id = :id"
            ),
            {"m": minutes, "id": document_id},
        )
        assert updated.rowcount == 1  # type: ignore[attr-defined]
        db.commit()


def stuck_after() -> int:
    return get_settings().pipeline_stuck_minutes


def test_an_upload_the_broker_never_got_is_processed_later(
    db: Session, asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*args: object, **kwargs: object) -> None:
        raise ConnectionRefusedError

    with monkeypatch.context() as broker:
        broker.setattr(TASKS["preprocess"], "apply_async", down)
        document_id = upload(asha_client)
    assert status_of(asha.id, document_id) == S.QUEUED
    age(asha.id, document_id, stuck_after() + 1)

    assert requeue_stuck() == 1

    assert status_of(asha.id, document_id) == S.PROCESSED


@pytest.mark.parametrize(
    ("status", "stage"),
    [
        (S.QUEUED, "preprocess"),
        (S.PREPROCESSING, "preprocess"),
        (S.QUALITY, "quality"),
        (S.TRIAGE, "triage"),
        (S.EXTRACTING, "extract"),
        (S.VALIDATING, "validate"),
    ],
)
def test_a_stuck_document_gets_the_stage_it_is_in(
    db: Session, asha: User, monkeypatch: pytest.MonkeyPatch, status: S, stage: str
) -> None:
    queued: list[tuple[str, str, str]] = []
    monkeypatch.setattr(tasks, "queue_stage", lambda name, u, d: queued.append((name, u, d)))
    document = make_document(asha.id, status)
    age(asha.id, document.id, stuck_after() + 1)

    assert requeue_stuck() == 1

    assert queued == [(stage, str(asha.id), str(document.id))]


def test_documents_still_moving_or_finished_are_left_alone(
    db: Session, asha: User, ben: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    queued: list[str] = []
    monkeypatch.setattr(tasks, "queue_stage", lambda name, u, d: queued.append(d))
    recent = make_document(asha.id, S.TRIAGE)
    age(asha.id, recent.id, stuck_after() - 5)
    for status in (S.PROCESSED, S.NEEDS_REVIEW, S.FAILED, S.PASSWORD_NEEDED, S.NOT_A_BILL):
        age(asha.id, make_document(asha.id, status).id, stuck_after() + 60)
    stuck = make_document(ben.id, S.EXTRACTING)
    age(ben.id, stuck.id, stuck_after() + 1)

    assert requeue_stuck() == 1

    assert queued == [str(stuck.id)]


def test_a_document_is_queued_again_once_per_time_limit(
    db: Session, asha: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    queued: list[str] = []
    monkeypatch.setattr(tasks, "queue_stage", lambda name, u, d: queued.append(d))
    document = make_document(asha.id, S.TRIAGE)
    age(asha.id, document.id, stuck_after() + 1)

    assert requeue_stuck() == 1
    assert requeue_stuck() == 0  # its message may just be waiting behind others

    assert queued == [str(document.id)]


def test_a_broker_still_down_leaves_the_document_for_the_next_run(
    db: Session, asha: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(name: str, user_id: str, document_id: str) -> None:
        raise ConnectionRefusedError

    document = make_document(asha.id, S.QUEUED)
    age(asha.id, document.id, stuck_after() + 1)
    with monkeypatch.context() as broker:
        broker.setattr(tasks, "queue_stage", down)
        assert requeue_stuck() == 0

    queued: list[str] = []
    monkeypatch.setattr(tasks, "queue_stage", lambda name, u, d: queued.append(d))
    assert requeue_stuck() == 1
    assert queued == [str(document.id)]


def test_the_sweep_runs_every_15_minutes_on_the_maintenance_queue() -> None:
    entry = celery_app.conf.beat_schedule["requeue-stuck-documents"]
    assert entry["task"] == "pipeline.requeue_stuck"
    assert entry["options"] == {"queue": "maintenance"}
    assert sorted(entry["schedule"].minute) == [11, 26, 41, 56]

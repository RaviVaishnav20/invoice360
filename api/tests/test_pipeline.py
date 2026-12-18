"""Pipeline tasks: stub stages, running as the document's user, idempotency, failure (S-5.1)."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.documents import service
from app.models import Document, DocumentStatus, User
from app.pipeline import tasks
from app.pipeline.tasks import STAGES, TASKS, Stage
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    FULL_PATH,
    Listener,
    events_of,
    jpeg,
    make_document,
    path_of,
    status_of,
    upload,
)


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


def test_an_upload_goes_through_every_stage_to_processed(
    asha: User, asha_client: TestClient
) -> None:
    document_id = upload(asha_client)
    assert status_of(asha.id, document_id) == DocumentStatus.PROCESSED
    assert path_of(asha.id, document_id) == FULL_PATH


def test_every_change_is_published_to_the_users_channel(
    asha: User, asha_client: TestClient
) -> None:
    listener = Listener(asha.id)
    try:
        document_id = upload(asha_client)
        messages = listener.messages()
    finally:
        listener.close()
    assert [(m["from_status"], m["to_status"]) for m in messages] == FULL_PATH
    assert {m["document_id"] for m in messages} == {str(document_id)}


def test_stages_use_the_pipeline_and_llm_queues() -> None:
    assert {name: s.queue for name, s in STAGES.items()} == {
        "preprocess": "pipeline",
        "quality": "pipeline",
        "triage": "llm",
        "extract": "llm",
        "validate": "pipeline",
    }


def test_a_task_runs_as_the_documents_user(asha: User, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []

    def work(db: Session, stage: Stage, document: Document) -> None:
        seen.append(db.scalar(text("SELECT current_setting('app.user_id', true)")))

    monkeypatch.setattr(tasks, "_stub_work", work)
    monkeypatch.setattr(tasks, "STAGE_WORK", {})
    document = make_document(asha.id)
    TASKS["preprocess"].apply(args=(str(asha.id), str(document.id)))
    assert seen == [str(asha.id)] * len(STAGES)
    assert status_of(asha.id, document.id) == DocumentStatus.PROCESSED


def test_a_task_for_one_user_cant_touch_another_users_document(asha: User, ben: User) -> None:
    bens = make_document(ben.id)
    result = TASKS["preprocess"].apply(args=(str(asha.id), str(bens.id)))
    assert result.get() is False
    assert status_of(ben.id, bens.id) == DocumentStatus.QUEUED
    assert events_of(ben.id, bens.id) == []


def test_a_repeated_message_does_nothing(asha: User, asha_client: TestClient) -> None:
    document_id = upload(asha_client)
    before = path_of(asha.id, document_id)
    for name in STAGES:
        assert TASKS[name].apply(args=(str(asha.id), str(document_id))).get() is False
    assert path_of(asha.id, document_id) == before


def test_a_message_delivered_again_mid_stage_resumes_it(
    asha: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker died after moving the document into `quality`: the redelivered task finishes."""
    # This document has no pages to classify or read, and so no invoice to validate.
    monkeypatch.delitem(tasks.STAGE_WORK, "triage")
    monkeypatch.delitem(tasks.STAGE_WORK, "extract")
    monkeypatch.delitem(tasks.STAGE_WORK, "validate")
    document = make_document(asha.id, DocumentStatus.QUALITY)
    assert TASKS["quality"].apply(args=(str(asha.id), str(document.id))).get() is True
    assert status_of(asha.id, document.id) == DocumentStatus.PROCESSED


def test_a_failing_stage_marks_the_document_failed_without_the_message(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def work(db: Session, stage: Stage, document: Document) -> None:
        raise ValueError("Total AED 1,234 for card 4111")  # could quote the document

    monkeypatch.setitem(tasks.STAGE_WORK, "validate", work)
    document_id = upload(asha_client)
    assert status_of(asha.id, document_id) == DocumentStatus.FAILED
    last = events_of(asha.id, document_id)[-1]
    assert (last.from_status, last.to_status) == ("validating", "failed")
    assert last.details == {"stage": "validate", "error": "ValueError"}


def test_a_duplicate_is_not_queued(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = jpeg()
    upload(asha_client, data)
    started: list[uuid.UUID] = []
    monkeypatch.setattr(service, "start_pipeline", lambda _u, doc: started.append(doc))
    duplicate = upload(asha_client, data)
    assert started == []
    assert status_of(asha.id, duplicate) == DocumentStatus.DUPLICATE


def test_connection_errors_are_retried_with_backoff() -> None:
    from redis.exceptions import ConnectionError as RedisConnectionError
    from sqlalchemy.exc import OperationalError

    task = tasks.UserDocumentTask
    assert isinstance(TASKS["preprocess"], task)
    assert set(task.autoretry_for) == {OperationalError, RedisConnectionError}
    assert task.retry_backoff
    assert task.max_retries == 3


def test_each_queue_has_its_own_routing() -> None:
    from app.worker import QUEUES, celery_app

    queues = celery_app.amqp.queues
    for name in QUEUES:
        assert (queues[name].exchange.name, queues[name].routing_key) == (name, name)


def test_an_unreachable_broker_doesnt_fail_the_upload(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*args: object, **kwargs: object) -> None:
        raise ConnectionRefusedError

    monkeypatch.setattr(TASKS["preprocess"], "apply_async", down)
    document_id = upload(asha_client)
    assert status_of(asha.id, document_id) == DocumentStatus.QUEUED

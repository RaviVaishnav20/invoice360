"""`GET /events`: live status changes, one user's only (S-5.1)."""

import asyncio
import json
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.documents.states import publish
from app.events import router as events_router
from app.events.router import format_event, status_stream
from app.main import app
from app.models import User
from tests.helpers import make_user, signed_in


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


def change(user_id: uuid.UUID, to_status: str = "preprocessing") -> dict[str, str]:
    return {
        "user_id": str(user_id),
        "document_id": str(uuid.uuid4()),
        "batch_id": str(uuid.uuid4()),
        "from_status": "queued",
        "to_status": to_status,
        "at": "2026-12-17T10:00:00+00:00",
    }


async def _signed_in() -> bool:
    return True


async def _signed_out() -> bool:
    return False


async def collect(
    user_id: uuid.UUID,
    after_subscribe: Callable[[], None],
    still_signed_in: Callable[[], Awaitable[bool]] = _signed_in,
    *,
    heartbeat: float = 0.3,
    wait: float = 1.0,
) -> list[str]:
    """What `status_stream` sends in `wait` seconds after subscribing (or until it ends)."""
    stream: AsyncGenerator[str] = status_stream(user_id, still_signed_in, heartbeat=heartbeat)
    chunks = [await anext(stream)]  # subscribed once the first chunk is sent
    after_subscribe()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    try:
        while (left := deadline - loop.time()) > 0:
            try:
                chunks.append(await asyncio.wait_for(anext(stream), timeout=left))
            except (TimeoutError, StopAsyncIteration):
                break
    finally:
        await stream.aclose()
    return chunks


def data_of(chunks: list[str]) -> list[dict[str, str]]:
    return [
        json.loads(chunk.split("data: ", 1)[1])
        for chunk in chunks
        if chunk.startswith("event: status")
    ]


def test_signed_out_gets_401(clean_state: None) -> None:
    with TestClient(app) as client:
        assert client.get("/events").status_code == 401


def test_a_user_gets_their_own_changes_and_never_another_users(asha: User, ben: User) -> None:
    mine = change(asha.id)
    theirs = change(ben.id)

    def send() -> None:
        publish(theirs)
        publish(mine)

    chunks = asyncio.run(collect(asha.id, send))
    assert data_of(chunks) == [{k: v for k, v in mine.items() if k != "user_id"}]
    assert theirs["document_id"] not in "".join(chunks)


def test_the_stream_opens_with_a_retry_hint(asha: User) -> None:
    chunks = asyncio.run(collect(asha.id, lambda: None, wait=0.1))
    assert chunks[0].startswith("retry: 3000\n")


def test_a_heartbeat_keeps_the_stream_open_while_signed_in(asha: User) -> None:
    chunks = asyncio.run(collect(asha.id, lambda: None, heartbeat=0.1, wait=0.5))
    assert ": ping\n\n" in chunks


def test_the_stream_ends_when_the_session_ends(asha: User) -> None:
    async def run() -> list[str]:
        return await collect(asha.id, lambda: None, _signed_out, heartbeat=0.1, wait=3.0)

    chunks = asyncio.run(run())
    assert ": ping\n\n" not in chunks  # ended at the first check, well before `wait`


def test_a_message_for_another_user_is_dropped_even_on_the_wrong_channel(asha: User) -> None:
    other = change(uuid.uuid4())
    assert format_event(asha.id, json.dumps(other)) is None
    assert format_event(asha.id, "not json") is None
    assert format_event(asha.id, json.dumps(change(asha.id))) is not None


def test_the_stream_is_for_the_session_user_whatever_the_request_says(
    asha: User, ben: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_stream(
        user_id: uuid.UUID, still_signed_in: Callable[[], Awaitable[bool]]
    ) -> AsyncIterator[str]:
        yield f"user {user_id}\n\n"

    monkeypatch.setattr(events_router, "status_stream", fake_stream)
    with signed_in(asha.email) as client:
        response = client.get("/events", params={"user_id": str(ben.id)})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert response.text == f"user {asha.id}\n\n"


def test_a_disabled_user_gets_401(asha: User, db: Session) -> None:
    with signed_in(asha.email) as client:
        asha.status = "disabled"
        db.commit()
        assert client.get("/events").status_code == 401

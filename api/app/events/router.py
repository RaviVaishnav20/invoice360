"""`GET /events`: the signed-in user's document status changes, as server-sent events (S-5.1).

Status changes are published to Redis, one channel per user (`app.documents.states`). This
endpoint subscribes only to the channel of the user its session cookie belongs to. Nothing in the
request can choose another channel, so one user's events never reach another.

It checks the session once at the start (with a short database session that's closed before
streaming, so an open stream holds no database connection), then on every heartbeat, without
renewing it. The stream ends when the user signs out or is disabled.

    event: status
    data: {"document_id": "…", "batch_id": "…", "from_status": "queued",
           "to_status": "preprocessing", "at": "…"}
"""

import json
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable

import redis.asyncio as aioredis
from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from app.auth.deps import NOT_SIGNED_IN, NOT_WHILE_VIEWING, get_session_store, get_view_as_store
from app.auth.temporary import CHOOSE_PASSWORD
from app.config import get_settings
from app.db import get_sessionmaker
from app.documents.states import user_channel
from app.models import User, UserStatus
from app.redis_client import get_redis

log = logging.getLogger(__name__)

router = APIRouter(tags=["events"])

HEARTBEAT_SECONDS = 15.0
RETRY_MS = 3000
_FIELDS = ("document_id", "batch_id", "from_status", "to_status", "at")


def _active_user(token: str) -> uuid.UUID | None:
    """The session's user if it exists and the user is active; doesn't renew the session."""
    user_id = get_session_store(get_redis()).peek(token)
    if user_id is None:
        return None
    with get_sessionmaker()() as db:
        user = db.get(User, user_id)
        return user.id if user is not None and user.status == UserStatus.ACTIVE else None


def _has_temporary_password(user_id: uuid.UUID) -> bool:
    with get_sessionmaker()() as db:
        user = db.get(User, user_id)
        return user is not None and user.must_change_password


def _viewing_as(token: str) -> bool:
    """True while the session is an admin's "view as" (S-15.2): the stream isn't spending."""
    return get_view_as_store(get_redis()).peek(token) is not None


def format_event(user_id: uuid.UUID, raw: str | bytes) -> str | None:
    """One published change as an SSE message, or None if it isn't for `user_id` or is malformed.
    Only the listed fields are sent."""
    try:
        payload = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(payload, dict) or payload.get("user_id") != str(user_id):
        return None
    data = {k: payload.get(k) for k in _FIELDS}
    return f"event: status\ndata: {json.dumps(data)}\n\n"


async def status_stream(
    user_id: uuid.UUID,
    still_signed_in: Callable[[], Awaitable[bool]],
    *,
    heartbeat: float = HEARTBEAT_SECONDS,
) -> AsyncGenerator[str]:
    """Server-sent events for one user until their session ends (or the client goes away)."""
    client = aioredis.Redis.from_url(get_settings().secret("redis_url").get_secret_value())
    pubsub = client.pubsub()
    try:
        await pubsub.subscribe(user_channel(user_id))
        yield f"retry: {RETRY_MS}\n: connected\n\n"
        last_check = time.monotonic()
        while True:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=heartbeat)
            if message is not None and message.get("type") == "message":
                text = format_event(user_id, message["data"])
                if text is not None:
                    yield text
            if time.monotonic() - last_check >= heartbeat:
                if not await still_signed_in():
                    return
                last_check = time.monotonic()
                yield ": ping\n\n"
    finally:
        try:
            await pubsub.unsubscribe()
            await pubsub.aclose()
            await client.aclose()
        except Exception:  # the stream is over either way
            log.debug("could not close an event stream cleanly", exc_info=True)


@router.get("/events", responses={401: {}})
async def events(request: Request) -> StreamingResponse:
    """Stream the signed-in user's document status changes (text/event-stream)."""
    token = request.cookies.get(get_settings().session_cookie_name)
    user_id = await run_in_threadpool(_active_user, token) if token else None
    if token is None or user_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, NOT_SIGNED_IN)
    if await run_in_threadpool(_has_temporary_password, user_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, CHOOSE_PASSWORD)
    if await run_in_threadpool(_viewing_as, token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, NOT_WHILE_VIEWING)
    session_token: str = token

    async def still_signed_in() -> bool:
        return await run_in_threadpool(_active_user, session_token) == user_id

    return StreamingResponse(
        status_stream(user_id, still_signed_in),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )

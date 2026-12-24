"""Request rate limits on sign-in, uploads and the token endpoints (S-33.5, architecture §15).

A fixed window per key, counted in Redis: the first request of a window starts a counter that
expires with the window, and a request over the limit gets 429 with `Retry-After`. The Shortcut
upload is limited by client IP (before anyone is known, so guessing tokens is slowed too); the
signed-in endpoints by user.

Sign-in counts only failed attempts per client IP: what it stops is guessing, and every user of a
household shares one home address, so successful sign-ins must never use it up. It sits on top of
the per-email lockout (app.auth.lockout), which stops guessing one account's password from many
addresses; this one stops trying many accounts from one address.

Client IP: the API is reached only through the web app (its port is bound to 127.0.0.1). Next.js
passes `X-Forwarded-For` on as it received it and sets it to the peer's address when absent. In
front of the web app, Caddy replaces the header with the client's address and Cloudflare appends
the client's address to whatever the client sent. So the last entry is the real client in every
setup, and earlier entries may be forged.
"""

import hashlib
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

import redis
from fastapi import Depends, HTTPException, Request
from fastapi import status as http

from app.auth.deps import CurrentUser
from app.config import get_settings
from app.redis_client import get_redis

logger = logging.getLogger(__name__)

TOO_MANY = "Too many requests. Wait a minute and try again."
_PREFIX = "ratelimit:"
WINDOW_SECONDS = 60


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    retry_after: int  # seconds until the window ends; 0 when allowed


def _name(scope: str, key: str) -> str:
    return f"{_PREFIX}{scope}:{hashlib.sha256(key.encode()).hexdigest()}"


def hit(client: redis.Redis, scope: str, key: str, limit: int) -> Verdict:
    """Count one request for `key` in `scope`; refuse it when this minute's `limit` is used."""
    pipe = client.pipeline()
    pipe.incr(_name(scope, key))
    pipe.expire(_name(scope, key), WINDOW_SECONDS, nx=True)
    pipe.ttl(_name(scope, key))
    count, _set, ttl = pipe.execute()
    if int(count) <= limit:
        return Verdict(True, 0)
    return Verdict(False, max(int(ttl), 1))


def used_up(client: redis.Redis, scope: str, key: str, limit: int) -> Verdict:
    """Whether this minute's `limit` for `key` is already used, counting nothing."""
    pipe = client.pipeline()
    pipe.get(_name(scope, key))
    pipe.ttl(_name(scope, key))
    count, ttl = pipe.execute()
    if count is None or int(count) < limit:
        return Verdict(True, 0)
    return Verdict(False, max(int(ttl), 1))


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    last = forwarded.rsplit(",", 1)[-1].strip()
    if last:
        return last
    return request.client.host if request.client else "unknown"


def _refuse(scope: str, verdict: Verdict) -> None:
    if not verdict.allowed:
        logger.info("Rate limit reached: %s", scope)
        raise HTTPException(
            http.HTTP_429_TOO_MANY_REQUESTS,
            TOO_MANY,
            headers={"Retry-After": str(verdict.retry_after)},
        )


Limit = Callable[[], int]  # read from settings on each request, so tests can change them


def limit_by_ip(scope: str, limit: Limit) -> Callable[..., None]:
    """A dependency that limits an endpoint by client IP."""

    def dependency(request: Request, client: Annotated[redis.Redis, Depends(get_redis)]) -> None:
        _refuse(scope, hit(client, scope, client_ip(request), limit()))

    return dependency


def limit_by_user(scope: str, limit: Limit) -> Callable[..., None]:
    """A dependency that limits an endpoint by the signed-in user (401 when signed out)."""

    def dependency(user: CurrentUser, client: Annotated[redis.Redis, Depends(get_redis)]) -> None:
        check_user(client, scope, user.id, limit())

    return dependency


def check_user(client: redis.Redis, scope: str, user_id: uuid.UUID, limit: int) -> None:
    """Limit by user, for an endpoint that finds its user itself. 429 when over the limit."""
    _refuse(scope, hit(client, scope, str(user_id), limit))


def upload_limit() -> int:
    return get_settings().rate_limit_upload_per_minute


def _sign_in_failures() -> int:
    return get_settings().rate_limit_sign_in_failures_per_minute


def limit_sign_in(request: Request, client: Annotated[redis.Redis, Depends(get_redis)]) -> None:
    """A dependency for sign-in: 429 once this address has failed too often this minute."""
    _refuse("sign_in", used_up(client, "sign_in", client_ip(request), _sign_in_failures()))


def record_sign_in_failure(client: redis.Redis, request: Request) -> None:
    hit(client, "sign_in", client_ip(request), _sign_in_failures())


limit_token_upload = limit_by_ip(
    "token_upload", lambda: get_settings().rate_limit_token_upload_per_minute
)
limit_upload = limit_by_user("upload", upload_limit)
limit_tokens = limit_by_user("tokens", lambda: get_settings().rate_limit_tokens_per_minute)

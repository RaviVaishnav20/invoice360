"""Server-side sessions in Redis.

The browser holds a random token in an httpOnly cookie. Redis stores only the SHA-256 of the
token, mapped to the user ID and the time the session began (`<user id>:<unix seconds>`).

A session ends after `ttl_seconds` without use (sliding: each `get` renews it), and in any case
`max_age_seconds` after it began, however often it is used (S-36.7, REVIEW L1): the key's expiry
is never set past that moment. A session saved before S-36.7 holds only the user ID; its limit
counts from the first time it is read.

Each user also has a set of their session keys (`user_sessions:<user_id>`), so every session of a
user can be ended at once (disable, password reset, role change). Keys in the set may outlive their
session; they are pruned when the user next signs in and are harmless meanwhile.
"""

import contextlib
import hashlib
import secrets
import time
import uuid
from collections.abc import Callable

import redis

_PREFIX = "session:"
_USER_PREFIX = "user_sessions:"


def _key(token: str) -> str:
    return _PREFIX + hashlib.sha256(token.encode()).hexdigest()


def _user_key(user_id: uuid.UUID) -> str:
    return f"{_USER_PREFIX}{user_id}"


def _text(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


def _parse(value: bytes | str) -> tuple[uuid.UUID, int | None]:
    """The user ID and start time of a stored session (None for one saved before S-36.7).
    Raises ValueError for anything else."""
    user, sep, started = _text(value).partition(":")
    return uuid.UUID(user), (int(started) if sep else None)


class SessionStore:
    def __init__(
        self,
        client: redis.Redis,
        ttl_seconds: int,
        max_age_seconds: int,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._redis = client
        self._ttl = ttl_seconds
        self._max_age = max_age_seconds
        self._clock = clock

    def _now(self) -> int:
        return int(self._clock())

    def _expiry(self, started: int) -> int:
        """Seconds the session may live from now: the idle limit, cut at its absolute end."""
        return min(self._ttl, started + self._max_age - self._now())

    def create(self, user_id: uuid.UUID) -> str:
        token = secrets.token_urlsafe(32)
        key = _key(token)
        self._prune(user_id)
        with self._redis.pipeline() as pipe:
            pipe.set(key, f"{user_id}:{self._now()}", ex=min(self._ttl, self._max_age))
            pipe.sadd(_user_key(user_id), key)
            pipe.execute()
        return token

    def get(self, token: str) -> uuid.UUID | None:
        """The session's user ID, renewing its idle expiry up to its absolute limit; None if
        unknown or expired."""
        return self._read(token, renew=True)

    def peek(self, token: str) -> uuid.UUID | None:
        """Like `get`, without renewing the expiry (for long-lived connections that shouldn't
        keep a session alive by themselves)."""
        return self._read(token, renew=False)

    def _read(self, token: str, *, renew: bool) -> uuid.UUID | None:
        key = _key(token)
        value = self._redis.get(key)
        if value is None:
            return None
        try:
            user_id, started = _parse(value)
        except ValueError:
            self._redis.delete(key)
            return None
        if started is None:  # saved before S-36.7: its absolute limit starts now
            started = self._now()
            self._redis.set(key, f"{user_id}:{started}", keepttl=True)
        remaining = self._expiry(started)
        if remaining <= 0:
            self.delete(token)
            return None
        if renew:
            self._redis.expire(key, remaining)
        return user_id

    def delete(self, token: str) -> None:
        key = _key(token)
        value = self._redis.getdel(key)
        if value is not None:
            with contextlib.suppress(ValueError):
                self._redis.srem(_user_key(_parse(value)[0]), key)

    def revoke_all(self, user_id: uuid.UUID, keep_token: str | None = None) -> int:
        """End every session of a user, except `keep_token` if given. Returns how many ended."""
        user_key = _user_key(user_id)
        keep = _key(keep_token) if keep_token else None
        keys = [_text(k) for k in self._redis.smembers(user_key)]
        doomed = [k for k in keys if k != keep]
        if not doomed:
            return 0
        with self._redis.pipeline() as pipe:
            pipe.delete(*doomed)
            pipe.srem(user_key, *doomed)
            results = pipe.execute()
        return int(results[0])

    def _prune(self, user_id: uuid.UUID) -> None:
        """Drop keys of sessions that have expired from the user's set."""
        user_key = _user_key(user_id)
        keys = [_text(k) for k in self._redis.smembers(user_key)]
        if not keys:
            return
        with self._redis.pipeline() as pipe:
            for k in keys:
                pipe.exists(k)
            alive = pipe.execute()
        gone = [k for k, found in zip(keys, alive, strict=True) if not found]
        if gone:
            self._redis.srem(user_key, *gone)

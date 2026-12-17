"""Server-side sessions in Redis.

The browser holds a random token in an httpOnly cookie. Redis stores only the SHA-256 of the
token, mapped to the user ID, with a sliding expiry.

Each user also has a set of their session keys (`user_sessions:<user_id>`), so every session of a
user can be ended at once (disable, password reset, role change). Keys in the set may outlive their
session; they are pruned when the user next signs in and are harmless meanwhile.
"""

import contextlib
import hashlib
import secrets
import uuid

import redis

_PREFIX = "session:"
_USER_PREFIX = "user_sessions:"


def _key(token: str) -> str:
    return _PREFIX + hashlib.sha256(token.encode()).hexdigest()


def _user_key(user_id: uuid.UUID) -> str:
    return f"{_USER_PREFIX}{user_id}"


def _text(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


class SessionStore:
    def __init__(self, client: redis.Redis, ttl_seconds: int) -> None:
        self._redis = client
        self._ttl = ttl_seconds

    def create(self, user_id: uuid.UUID) -> str:
        token = secrets.token_urlsafe(32)
        key = _key(token)
        self._prune(user_id)
        with self._redis.pipeline() as pipe:
            pipe.set(key, str(user_id), ex=self._ttl)
            pipe.sadd(_user_key(user_id), key)
            pipe.execute()
        return token

    def get(self, token: str) -> uuid.UUID | None:
        """The session's user ID, renewing its expiry; None if unknown or expired."""
        key = _key(token)
        value = self._redis.getex(key, ex=self._ttl)
        if value is None:
            return None
        try:
            return uuid.UUID(_text(value))
        except ValueError:
            self._redis.delete(key)
            return None

    def peek(self, token: str) -> uuid.UUID | None:
        """Like `get`, without renewing the expiry (for long-lived connections that shouldn't
        keep a session alive by themselves)."""
        value = self._redis.get(_key(token))
        if value is None:
            return None
        try:
            return uuid.UUID(_text(value))
        except ValueError:
            return None

    def delete(self, token: str) -> None:
        key = _key(token)
        value = self._redis.getdel(key)
        if value is not None:
            with contextlib.suppress(ValueError):
                self._redis.srem(_user_key(uuid.UUID(_text(value))), key)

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

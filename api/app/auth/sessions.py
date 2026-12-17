"""Server-side sessions in Redis.

The browser holds a random token in an httpOnly cookie. Redis stores only the SHA-256 of the
token, mapped to the user ID, with a sliding expiry.
"""

import hashlib
import secrets
import uuid

import redis

_PREFIX = "session:"


def _key(token: str) -> str:
    return _PREFIX + hashlib.sha256(token.encode()).hexdigest()


class SessionStore:
    def __init__(self, client: redis.Redis, ttl_seconds: int) -> None:
        self._redis = client
        self._ttl = ttl_seconds

    def create(self, user_id: uuid.UUID) -> str:
        token = secrets.token_urlsafe(32)
        self._redis.set(_key(token), str(user_id), ex=self._ttl)
        return token

    def get(self, token: str) -> uuid.UUID | None:
        """The session's user ID, renewing its expiry; None if unknown or expired."""
        key = _key(token)
        value = self._redis.getex(key, ex=self._ttl)
        if value is None:
            return None
        try:
            return uuid.UUID(value.decode() if isinstance(value, bytes) else value)
        except ValueError:
            self._redis.delete(key)
            return None

    def delete(self, token: str) -> None:
        self._redis.delete(_key(token))

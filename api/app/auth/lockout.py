"""Login lockout: after N failed attempts for an email, refuse sign-in for a while.

Failures are counted in Redis under a hash of the email. Each failure restarts the window, so the
lock lasts `lockout_seconds` from the last counted failure. Attempts made while locked are refused
without being counted.
"""

import hashlib

import redis

_PREFIX = "login_failures:"


def _key(email: str) -> str:
    return _PREFIX + hashlib.sha256(email.encode()).hexdigest()


class LoginLockout:
    def __init__(self, client: redis.Redis, max_failures: int, lockout_seconds: int) -> None:
        self._redis = client
        self._max = max_failures
        self._seconds = lockout_seconds

    def is_locked(self, email: str) -> bool:
        count = self._redis.get(_key(email))
        return count is not None and int(count) >= self._max

    def record_failure(self, email: str) -> None:
        key = _key(email)
        with self._redis.pipeline() as pipe:
            pipe.incr(key)
            pipe.expire(key, self._seconds)
            pipe.execute()

    def clear(self, email: str) -> None:
        self._redis.delete(_key(email))

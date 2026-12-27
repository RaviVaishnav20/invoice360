"""Login lockout: after too many failed attempts for an email, refuse sign-in for a while.

Two counts in Redis, under hashes of the email and the address (S-34.27):

- **Per email and client address** (`login_max_failures`, 5). Each failure restarts the window, so
  the lock lasts `lockout_seconds` from the last counted failure. Someone else's failures, at
  another address, don't lock the user out.
- **Per email, from every address** (`login_max_failures_all_ips`, 50, within `lockout_seconds` of
  the first). Stops guessing one account's password from many addresses.

Attempts made while locked are refused without being counted. Changing your own password counts
under `SIGNED_IN` instead of an address: a stolen session can't get more guesses by moving, and
failed sign-ins elsewhere don't stop the user from changing it.
"""

import hashlib

import redis

_PREFIX = "login_failures:"
_ALL = "all"
SIGNED_IN = "signed-in"


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _key(email: str, source: str) -> str:
    return f"{_PREFIX}{_hash(email)}:{_hash(source)}"


def _all_key(email: str) -> str:
    return f"{_PREFIX}{_hash(email)}:{_ALL}"


class LoginLockout:
    def __init__(
        self, client: redis.Redis, max_failures: int, max_failures_all: int, lockout_seconds: int
    ) -> None:
        self._redis = client
        self._max = max_failures
        self._max_all = max_failures_all
        self._seconds = lockout_seconds

    def is_locked(self, email: str, source: str) -> bool:
        """`source`: the client's address, or `SIGNED_IN`."""
        here = int(self._redis.get(_key(email, source)) or 0)
        if source == SIGNED_IN:
            return here >= self._max
        return here >= self._max or int(self._redis.get(_all_key(email)) or 0) >= self._max_all

    def record_failure(self, email: str, source: str) -> None:
        with self._redis.pipeline() as pipe:
            pipe.incr(_key(email, source))
            pipe.expire(_key(email, source), self._seconds)
            if source != SIGNED_IN:
                pipe.incr(_all_key(email))
                pipe.expire(_all_key(email), self._seconds, nx=True)
            pipe.execute()

    def clear(self, email: str, source: str) -> None:
        """Forget the failures from one source, after a success there. The count over every
        address stays: a guesser elsewhere doesn't start over when the user signs in."""
        self._redis.delete(_key(email, source))

    def clear_all(self, email: str) -> None:
        """Forget every failure for this email (an admin reset the password)."""
        keys = list(self._redis.scan_iter(match=f"{_PREFIX}{_hash(email)}:*"))
        if keys:
            self._redis.delete(*keys)

"""Retries with exponential backoff and full jitter, shared by every provider.

Each provider says which errors are worth retrying (429, 5xx, dropped connections, and once a 400
that refused the content) and may pass the server's `Retry-After`. Vendor SDK retries are turned
off so this is the only retry loop.
"""

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx2

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int  # retries after the first attempt; 0 means try once
    base_seconds: float
    max_seconds: float


@dataclass(frozen=True)
class Retryable:
    """A provider's verdict on an error: retry it, and wait at least `retry_after` if given.
    `max_retries`, when set, caps the retries for this kind of error below the policy's (a
    refused 400 is retried once, S-34.23)."""

    reason: str  # short and safe to log, e.g. "429" or "connection"
    retry_after: float | None = None
    max_retries: int | None = None


def backoff_seconds(policy: RetryPolicy, retry: int, retry_after: float | None) -> float:
    """Delay before retry number `retry` (0-based): random in [0, base * 2^retry], capped.
    A server's Retry-After wins when it is longer, still capped at `max_seconds`."""
    ceiling = min(policy.max_seconds, policy.base_seconds * (2**retry))
    delay = random.uniform(0, ceiling)  # noqa: S311 - jitter, not security
    if retry_after is not None:
        delay = max(delay, retry_after)
    return min(delay, policy.max_seconds)


def call_with_retries[T](
    call: Callable[[], T],
    *,
    policy: RetryPolicy,
    classify: Callable[[Exception], Retryable | None],
    label: str,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[T, int]:
    """Run `call`, retrying errors that `classify` marks retryable. Returns the result and the
    number of attempts. The last error is re-raised once retries run out."""
    attempt = 0
    while True:
        attempt += 1
        try:
            return call(), attempt
        except Exception as exc:
            verdict = classify(exc)
            retries_done = attempt - 1
            if verdict is None:
                raise
            limit = policy.max_retries
            if verdict.max_retries is not None:
                limit = min(limit, verdict.max_retries)
            if retries_done >= limit:
                raise
            delay = backoff_seconds(policy, retries_done, verdict.retry_after)
            log.warning(
                "%s: attempt %d failed (%s); retrying in %.1fs",
                label,
                attempt,
                verdict.reason,
                delay,
            )
            sleep(delay)


def retry_after_seconds(headers: httpx2.Headers) -> float | None:
    """The server's requested wait from `retry-after-ms` or `retry-after` (seconds), if any.
    An HTTP-date value is ignored and our own backoff applies."""
    for name, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
        value = headers.get(name)
        if value is not None:
            try:
                return max(0.0, float(value) * scale)
            except ValueError:
                continue
    return None

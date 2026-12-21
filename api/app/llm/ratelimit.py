"""A per-provider rate limiter shared by every worker through Redis (S-17.2, architecture §7, §14).

Each provider in `LLM_RATE_LIMITS` has two token buckets: requests per minute and tokens per
minute. A bucket holds at most one minute's quota and refills evenly. Before a call the router
takes one request and an estimate of the call's tokens; after it, `settle` corrects the token
bucket by what the call really used (the bucket may go below zero, which slows the next calls).

    reserved = limiter.acquire("claude", estimate_tokens(system, messages, images))
    ...call...
    limiter.settle("claude", reserved, usage.input_tokens + usage.output_tokens)

When there's no room, `acquire` sleeps until there is, but never longer than
`LLM_RATE_MAX_WAIT_SECONDS` in all: past that it raises `RateLimited`, and the pipeline puts the
job back on the queue (`app.pipeline.tasks`), so a worker isn't held waiting.

Both buckets are read and changed in one Lua script, so workers never race. If Redis can't be
reached the call goes ahead unlimited: the provider's own 429s and our backoff still protect it.
"""

import logging
import math
import time
from collections.abc import Callable, Mapping, Sequence

import redis

from app.config import RateLimit, Settings, get_settings
from app.llm.base import ChatMessage, ImageInput, RateLimited
from app.redis_client import get_redis

log = logging.getLogger(__name__)

KEY_PREFIX = "llm:rate"
# Rough token counts for the estimate taken before a call; `settle` corrects it afterwards.
CHARS_PER_TOKEN = 4
IMAGE_TOKENS = 1600  # a page image at our long edge, as the vendors count it
OUTPUT_TOKENS_ESTIMATE = 1000
MIN_SLEEP_SECONDS = 0.01

# KEYS: requests bucket, tokens bucket. ARGV: now (s), rpm, tpm, tokens, mode.
# mode "take": take 1 request and `tokens` if both fit and return "0", else the seconds until they
# would fit. mode "adjust": add -`tokens` to the token bucket (a negative value gives back).
# A limit of 0 turns its bucket off. Each bucket is a hash {level, ts}, refilled on read.
_SCRIPT = """
local now = tonumber(ARGV[1])
local function refill(key, limit)
  local level = tonumber(redis.call('HGET', key, 'level'))
  local ts = tonumber(redis.call('HGET', key, 'ts'))
  if level == nil or ts == nil then return limit end
  return math.min(limit, level + math.max(0, now - ts) * limit / 60)
end
local function save(key, level)
  redis.call('HSET', key, 'level', tostring(level), 'ts', tostring(now))
  redis.call('EXPIRE', key, 180)
end
local rpm = tonumber(ARGV[2])
local tpm = tonumber(ARGV[3])
local tokens = tonumber(ARGV[4])
if ARGV[5] == 'adjust' then
  if tpm > 0 then save(KEYS[2], math.min(tpm, refill(KEYS[2], tpm) - tokens)) end
  return '0'
end
local req = rpm > 0 and refill(KEYS[1], rpm) or 0
local tok = tpm > 0 and refill(KEYS[2], tpm) or 0
local wait = 0
if rpm > 0 and req < 1 then wait = math.max(wait, (1 - req) * 60 / rpm) end
if tpm > 0 and tok < tokens then wait = math.max(wait, (tokens - tok) * 60 / tpm) end
-- Float rounding can leave a sliver of a wait just after a sleep; it counts as room.
if wait < 0.001 then
  wait = 0
  req = req - 1
  tok = tok - tokens
end
if rpm > 0 then save(KEYS[1], req) end
if tpm > 0 then save(KEYS[2], tok) end
return tostring(wait)
"""


def estimate_tokens(
    system: str, messages: Sequence[ChatMessage], images: Sequence[ImageInput]
) -> int:
    """A rough token count for a call before it is made: its text, its images and a typical
    reply."""
    chars = len(system) + sum(len(m["content"]) for m in messages)
    return math.ceil(chars / CHARS_PER_TOKEN) + IMAGE_TOKENS * len(images) + OUTPUT_TOKENS_ESTIMATE


class RateLimiter:
    def __init__(
        self,
        client: redis.Redis,
        limits: Mapping[str, RateLimit],
        *,
        max_wait_seconds: float,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = client
        self._limits = limits
        self._max_wait = max_wait_seconds
        self._clock = clock
        self._sleep = sleep
        self._script = client.register_script(_SCRIPT)

    def _limit(self, provider: str) -> RateLimit | None:
        limit = self._limits.get(provider)
        if limit is None or (limit.rpm == 0 and limit.tpm == 0):
            return None
        return limit

    def _run(self, provider: str, limit: RateLimit, tokens: int, mode: str) -> float:
        keys = [f"{KEY_PREFIX}:{provider}:requests", f"{KEY_PREFIX}:{provider}:tokens"]
        args: list[str | int] = [repr(self._clock()), limit.rpm, limit.tpm, tokens, mode]
        return float(self._script(keys=keys, args=args))

    def acquire(self, provider: str, tokens: int) -> int:
        """Wait for room for one request of about `tokens` tokens and take it. Returns the tokens
        taken, to pass to `settle`. Raises `RateLimited` when the wait would pass the limit."""
        limit = self._limit(provider)
        if limit is None:
            return 0
        # A call bigger than a minute's quota still runs, once the bucket is full.
        tokens = min(tokens, limit.tpm) if limit.tpm else 0
        waited = 0.0
        while True:
            try:
                wait = self._run(provider, limit, tokens, "take")
            except redis.RedisError as exc:
                log.warning("rate limiter unavailable (%s); calling unlimited", type(exc).__name__)
                return 0
            if wait <= 0:
                return tokens
            if waited + wait > self._max_wait:
                raise RateLimited(provider, wait)
            log.info("%s: rate limit reached; waiting %.1fs", provider, wait)
            wait = max(wait, MIN_SLEEP_SECONDS)
            self._sleep(wait)
            waited += wait

    def settle(self, provider: str, reserved: int, used: int) -> None:
        """Correct the token bucket once a call's real token count is known."""
        limit = self._limit(provider)
        if limit is None or not limit.tpm or used == reserved:
            return
        try:
            self._run(provider, limit, used - reserved, "adjust")
        except redis.RedisError as exc:
            log.warning("rate limiter unavailable (%s); usage not counted", type(exc).__name__)


def limiter_for(settings: Settings | None = None) -> RateLimiter:
    """The limiter for `settings` (the app's own by default). Cheap to build: the buckets live in
    Redis, so every limiter for the same provider shares them."""
    settings = settings or get_settings()
    limits = {str(name): limit for name, limit in settings.llm_rate_limits.items()}
    return RateLimiter(get_redis(), limits, max_wait_seconds=settings.llm_rate_max_wait_seconds)

"""The per-provider rate limiter shared in Redis (S-17.2). Runs against the test Redis with a fake
clock: sleeping moves the clock, so no test waits for real."""

import uuid
from typing import Any

import pytest
import redis
from sqlalchemy import Engine, text

from app.config import RateLimit, Stage, get_settings
from app.llm import ChatMessage, ImageInput, LLMProviderError, RateLimited
from app.llm.ratelimit import (
    IMAGE_TOKENS,
    OUTPUT_TOKENS_ESTIMATE,
    RateLimiter,
    estimate_tokens,
    limiter_for,
)
from app.llm.router import CallContext, StageRouter
from app.redis_client import get_redis
from tests.test_llm_router import GOOD, MESSAGES, SCHEMA, FakeProvider


class FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.now = start
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def limiter(clock: FakeClock, max_wait: float = 120.0, **limits: RateLimit) -> RateLimiter:
    return RateLimiter(
        get_redis(), limits, max_wait_seconds=max_wait, clock=clock, sleep=clock.sleep
    )


# --- Buckets ------------------------------------------------------------------------------------


def test_a_provider_without_limits_is_never_held(clean_state: None, clock: FakeClock) -> None:
    lim = limiter(clock, claude=RateLimit(rpm=0, tpm=0))
    for _ in range(100):
        assert lim.acquire("claude", 5000) == 0
        assert lim.acquire("gpt", 5000) == 0
    assert clock.slept == []
    assert get_redis().keys("llm:rate:*") == []


def test_requests_per_minute_waits_for_the_next_request(
    clean_state: None, clock: FakeClock
) -> None:
    lim = limiter(clock, claude=RateLimit(rpm=3))
    for _ in range(3):
        lim.acquire("claude", 100)
    assert clock.slept == []
    lim.acquire("claude", 100)  # one request refills every 20s
    assert clock.slept == [pytest.approx(20.0)]


def test_tokens_per_minute_waits_for_enough_tokens(clean_state: None, clock: FakeClock) -> None:
    lim = limiter(clock, claude=RateLimit(tpm=1000))
    assert lim.acquire("claude", 600) == 600
    lim.acquire("claude", 600)  # 200 short, at 1000/60 a second
    assert clock.slept == [pytest.approx(12.0)]


def test_both_buckets_must_have_room(clean_state: None, clock: FakeClock) -> None:
    lim = limiter(clock, claude=RateLimit(rpm=60, tpm=1000))
    lim.acquire("claude", 1000)
    lim.acquire("claude", 10)  # a request is free (1/s) but the tokens aren't: 0.6s
    assert clock.slept == [pytest.approx(0.6)]


def test_a_long_wait_raises_rate_limited_instead(clean_state: None, clock: FakeClock) -> None:
    lim = limiter(clock, max_wait=5, claude=RateLimit(rpm=1))
    lim.acquire("claude", 100)
    with pytest.raises(RateLimited) as caught:
        lim.acquire("claude", 100)
    assert caught.value.status_code == 429
    assert caught.value.retry_after == pytest.approx(60.0)
    assert isinstance(caught.value, LLMProviderError)
    assert clock.slept == []


def test_a_full_bucket_holds_one_minutes_quota(clean_state: None, clock: FakeClock) -> None:
    lim = limiter(clock, claude=RateLimit(rpm=2))
    lim.acquire("claude", 1)
    clock.now += 3600  # idle for an hour: still only 2 requests at once
    lim.acquire("claude", 1)
    lim.acquire("claude", 1)
    assert clock.slept == []
    lim.acquire("claude", 1)
    assert clock.slept == [pytest.approx(30.0)]


def test_a_call_bigger_than_the_quota_still_runs(clean_state: None, clock: FakeClock) -> None:
    lim = limiter(clock, claude=RateLimit(tpm=1000))
    assert lim.acquire("claude", 50_000) == 1000
    assert clock.slept == []


def test_settle_gives_back_unused_tokens(clean_state: None, clock: FakeClock) -> None:
    lim = limiter(clock, claude=RateLimit(tpm=1000))
    reserved = lim.acquire("claude", 1000)
    lim.settle("claude", reserved, 200)
    lim.acquire("claude", 800)
    assert clock.slept == []


def test_settle_charges_tokens_used_beyond_the_estimate(
    clean_state: None, clock: FakeClock
) -> None:
    lim = limiter(clock, claude=RateLimit(tpm=600))
    reserved = lim.acquire("claude", 100)
    lim.settle("claude", reserved, 1100)  # 500 left - 1000 more = -500
    lim.acquire("claude", 100)  # needs 600 tokens back: a minute
    assert clock.slept == [pytest.approx(60.0)]


def test_each_provider_has_its_own_buckets(clean_state: None, clock: FakeClock) -> None:
    lim = limiter(clock, claude=RateLimit(rpm=1), gpt=RateLimit(rpm=1))
    lim.acquire("claude", 1)
    lim.acquire("gpt", 1)
    assert clock.slept == []


def test_buckets_are_shared_between_workers(clean_state: None, clock: FakeClock) -> None:
    one, two = limiter(clock, claude=RateLimit(rpm=1)), limiter(clock, claude=RateLimit(rpm=1))
    one.acquire("claude", 1)
    two.acquire("claude", 1)
    assert clock.slept == [pytest.approx(60.0)]


def test_without_redis_calls_go_ahead(clock: FakeClock) -> None:
    down = redis.Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.2)
    lim = RateLimiter(
        down, {"claude": RateLimit(rpm=1)}, max_wait_seconds=1, clock=clock, sleep=clock.sleep
    )
    assert lim.acquire("claude", 10) == 0
    lim.settle("claude", 10, 20)  # no error either


def test_limits_are_read_from_json_in_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_RATE_LIMITS", '{"claude": {"rpm": 50, "tpm": 200000}}')
    monkeypatch.setenv("LLM_RATE_MAX_WAIT_SECONDS", "7")
    get_settings.cache_clear()
    try:
        settings = get_settings()
    finally:
        get_settings.cache_clear()
    assert settings.llm_rate_limits == {"claude": RateLimit(rpm=50, tpm=200000)}
    assert limiter_for(settings)._max_wait == 7


def test_estimate_counts_text_images_and_a_reply() -> None:
    messages: list[ChatMessage] = [{"role": "user", "content": "x" * 400}]
    image = ImageInput(data=b"", media_type="image/png")
    assert estimate_tokens("y" * 400, messages, [image, image]) == (
        200 + 2 * IMAGE_TOKENS + OUTPUT_TOKENS_ESTIMATE
    )


# --- In the router ------------------------------------------------------------------------------


def _router(lim: RateLimiter, **providers: FakeProvider) -> StageRouter:
    settings = get_settings().model_copy(
        update={
            "llm_extract_provider": "claude",
            "llm_extract_fallback_provider": "gpt",
            "llm_extract_fallback_model_class": None,
        }
    )
    return StageRouter(
        Stage.EXTRACT, settings=settings, providers=lambda name: providers[name], limiter=lim
    )


def _call(router: StageRouter, user_id: uuid.UUID | None = None) -> dict[str, Any]:
    data, _ = router.complete_structured(
        "s", MESSAGES, [], SCHEMA, "receipt", context=CallContext(user_id=user_id)
    )
    return data


def _call_rows(owner_engine: Engine) -> list[Any]:
    with owner_engine.connect() as conn:
        return list(conn.execute(text("SELECT provider, status FROM llm_calls")))


def test_router_counts_each_calls_real_tokens(clean_state: None, clock: FakeClock) -> None:
    lim = limiter(clock, claude=RateLimit(tpm=10_000))
    claude = FakeProvider("claude", *[(3000, 1000)] * 4)
    router = _router(lim, claude=claude, gpt=FakeProvider("gpt"))
    for _ in range(3):  # ~1,005 estimated each; 4,000 counted: 10,000 → 6,000 → 2,000 → -2,000
        _call(router)
    assert clock.slept == []
    _call(router)  # needs ~3,005 back, at 10,000 a minute
    assert clock.slept == [pytest.approx(3005 * 60 / 10_000, abs=0.1)]


def test_a_limited_provider_falls_back_and_logs_no_call(
    clean_state: None, owner_engine: Engine, clock: FakeClock
) -> None:
    lim = limiter(clock, max_wait=1, claude=RateLimit(rpm=1))
    claude = FakeProvider("claude", (10, 1))
    gpt = FakeProvider("gpt", (10, 1))
    router = _router(lim, claude=claude, gpt=gpt)
    _call(router)
    assert _call(router) == GOOD  # claude has no room for a minute: gpt answers
    assert len(claude.models) == 1 and len(gpt.models) == 1
    assert sorted(_call_rows(owner_engine)) == [("claude", "ok"), ("gpt", "ok")]


def test_a_limited_call_without_fallback_raises_rate_limited(
    clean_state: None, clock: FakeClock
) -> None:
    lim = limiter(clock, max_wait=1, claude=RateLimit(rpm=1))
    claude = FakeProvider("claude", (10, 1))
    settings = get_settings().model_copy(
        update={"llm_extract_provider": "claude", "llm_extract_fallback_provider": None}
    )
    router = StageRouter(
        Stage.EXTRACT, settings=settings, providers=lambda name: claude, limiter=lim
    )
    _call(router)
    with pytest.raises(RateLimited):
        _call(router)

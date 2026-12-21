"""Throughput controls in the pipeline (S-17.2): rate-limited stages go back on the queue, and a
big batch finishes with low limits and a provider that answers 429. Tasks run eagerly, so a
requeue runs at once; the fake clock jumps by its delay instead."""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app.config import Provider, RateLimit, Stage, get_settings
from app.documents import merging
from app.llm import LLMProvider, LLMProviderError, Usage
from app.llm.ratelimit import RateLimiter
from app.llm.router import StageRouter
from app.models import DocumentStatus, User
from app.pipeline import extract, tasks, triage
from app.pipeline.tasks import REQUEUE_MAX_SECONDS, requeue_delay
from app.redis_client import get_redis
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import events_of, extract_fixture, jpeg, status_of, triage_fixture
from tests.test_ratelimit import FakeClock


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    """A fake clock that a requeue's delay moves forward, as if the worker waited for it."""
    fake = FakeClock()
    delays: list[float] = []

    def delay(requeues: int, retry_after: float | None) -> float:
        seconds = requeue_delay(requeues, retry_after)
        delays.append(seconds)
        fake.now += seconds
        return seconds

    monkeypatch.setattr(tasks, "requeue_delay", delay)
    fake.requeues = delays  # type: ignore[attr-defined]
    return fake


class ScriptedProvider(LLMProvider):
    """Answers with `answer`, but with a 429 on every `every`-th call (0: never)."""

    def __init__(self, name: Provider, answer: dict[str, Any], every: int = 0) -> None:
        self.name = name  # type: ignore[misc]
        self.answer = answer
        self.every = every
        self.calls = 0

    def complete_structured(self, *args: Any, model: str | None = None, **kw: Any) -> Any:
        self.calls += 1
        if self.every and self.calls % self.every == 0:
            raise LLMProviderError("Claude returned HTTP 429 (RateLimitError)", status_code=429)
        return dict(self.answer), Usage(self.name, model or "", 1500, 300, 10, 1)


def use_routers(
    monkeypatch: pytest.MonkeyPatch,
    limiter: RateLimiter,
    triage_provider: LLMProvider,
    extract_provider: LLMProvider,
) -> None:
    """Triage and extract go through real stage routers (rate limiter, llm_calls rows) with
    scripted providers, both on claude and without a fallback."""
    settings = get_settings().model_copy(
        update={
            "llm_triage_provider": "claude",
            "llm_triage_fallback_provider": None,
            "llm_extract_provider": "claude",
            "llm_extract_fallback_provider": None,
        }
    )

    def router(stage: Stage, provider: LLMProvider) -> StageRouter:
        return StageRouter(stage, settings=settings, providers=lambda _: provider, limiter=limiter)

    monkeypatch.setattr(triage, "get_provider", lambda stage: router(stage, triage_provider))
    monkeypatch.setattr(
        extract, "get_provider", lambda stage, override=None: router(stage, extract_provider)
    )


def limiter(clock: FakeClock, rpm: int, tpm: int = 0, max_wait: float = 1.0) -> RateLimiter:
    return RateLimiter(
        get_redis(),
        {"claude": RateLimit(rpm=rpm, tpm=tpm)},
        max_wait_seconds=max_wait,
        clock=clock,
        sleep=clock.sleep,
    )


def upload_batch(client: TestClient, count: int) -> list[uuid.UUID]:
    files = [("files", (f"bill-{i}.jpg", jpeg(), "image/jpeg")) for i in range(count)]
    response = client.post("/documents", files=files)
    assert response.status_code == 201, response.text
    return [uuid.UUID(r["document_id"]) for r in response.json()["results"]]


# --- Requeue delay ------------------------------------------------------------------------------


def test_requeue_delay_grows_with_jitter_and_a_cap() -> None:
    for n in range(10):
        ceiling = min(REQUEUE_MAX_SECONDS, 15 * 2**n)
        for _ in range(20):
            assert ceiling / 2 <= requeue_delay(n, None) <= ceiling
    assert requeue_delay(0, 90) == 90  # the server's wait wins
    assert requeue_delay(0, 10_000) == REQUEUE_MAX_SECONDS


# --- Requeue on 429 -----------------------------------------------------------------------------


def test_a_429_puts_the_stage_back_on_the_queue(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> None:
    triage_provider = ScriptedProvider("claude", triage_fixture("amazon_invoice"))
    extract_provider = ScriptedProvider("claude", extract_fixture("amazon_ae"))
    use_routers(monkeypatch, limiter(clock, rpm=0), triage_provider, extract_provider)

    calls: list[int] = []
    original = triage_provider.complete_structured

    def first_fails(*args: Any, **kw: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise LLMProviderError("Claude returned HTTP 429", status_code=429, retry_after=40)
        return original(*args, **kw)

    monkeypatch.setattr(triage_provider, "complete_structured", first_fails)
    [document_id] = upload_batch(asha_client, 1)

    assert status_of(asha.id, document_id) == DocumentStatus.PROCESSED
    assert len(calls) == 2
    assert clock.requeues == [pytest.approx(40, abs=20)]  # type: ignore[attr-defined]
    # The document stayed in triage while it waited: it never failed.
    statuses = [e.to_status for e in events_of(asha.id, document_id)]
    assert "failed" not in statuses and statuses.count("triage") == 1


def test_a_stage_still_limited_after_every_requeue_fails_the_document(
    asha: User,
    asha_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    clock: FakeClock,
) -> None:
    monkeypatch.setenv("LLM_REQUEUE_MAX", "2")
    get_settings.cache_clear()
    try:
        triage_provider = ScriptedProvider("claude", triage_fixture("amazon_invoice"), every=1)
        extract_provider = ScriptedProvider("claude", extract_fixture("amazon_ae"))
        use_routers(monkeypatch, limiter(clock, rpm=0), triage_provider, extract_provider)
        [document_id] = upload_batch(asha_client, 1)
    finally:
        get_settings.cache_clear()

    assert status_of(asha.id, document_id) == DocumentStatus.FAILED
    assert triage_provider.calls == 3  # the first try and 2 requeues
    last = events_of(asha.id, document_id)[-1]
    assert last.details == {"stage": "triage", "error": "LLMProviderError"}


def test_other_provider_errors_are_not_requeued(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch, clock: FakeClock
) -> None:
    class Broken(ScriptedProvider):
        def complete_structured(self, *args: Any, model: str | None = None, **kw: Any) -> Any:
            self.calls += 1
            raise LLMProviderError("Claude returned HTTP 500", status_code=500)

    broken = Broken("claude", {})
    use_routers(monkeypatch, limiter(clock, rpm=0), broken, broken)
    [document_id] = upload_batch(asha_client, 1)
    assert status_of(asha.id, document_id) == DocumentStatus.FAILED
    assert broken.calls == 1 and clock.requeues == []  # type: ignore[attr-defined]


# --- Acceptance: a big batch with low limits ----------------------------------------------------


def test_a_50_file_batch_finishes_with_low_limits_and_429s(
    asha: User,
    asha_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    owner_engine: Engine,
    clock: FakeClock,
) -> None:
    # 6 requests and 20,000 tokens a minute for 100 calls of ~1,800 tokens, and the provider
    # answers 429 to every 7th call.
    triage_provider = ScriptedProvider("claude", triage_fixture("amazon_invoice"), every=7)
    extract_provider = ScriptedProvider("claude", extract_fixture("amazon_ae"), every=7)
    use_routers(monkeypatch, limiter(clock, rpm=6, tpm=20_000), triage_provider, extract_provider)
    # Every document gets the same answer, so they'd be merged as pages of one invoice (S-17.3);
    # this test is about throughput, not merging.
    monkeypatch.setattr(merging, "merge_neighbours", lambda *_args, **_kwargs: None)

    documents = upload_batch(asha_client, 50)

    statuses = {status_of(asha.id, d) for d in documents}
    assert statuses == {DocumentStatus.PROCESSED}
    assert clock.requeues  # type: ignore[attr-defined]  # the limits did bite
    with owner_engine.connect() as conn:
        ok = conn.scalar(text("SELECT count(*) FROM llm_calls WHERE status = 'ok'"))
    assert ok == 100  # one good triage and one good extraction per document

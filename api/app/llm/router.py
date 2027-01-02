"""Model routing per stage, the fallback model, and the `llm_calls` log (S-4.3, architecture §14).

Pipeline code asks for a stage, never a vendor:

    data, usage = get_provider(Stage.EXTRACT).complete_structured(
        system, messages, images, schema, "invoice",
        context=CallContext(user_id=user.id, document_id=doc.id, prompt_version="extract/v1"),
    )

The stage's provider and deployment come from settings (`LLM_<STAGE>_PROVIDER`,
`LLM_<STAGE>_MODEL_CLASS`). When the primary still fails after its own retries (429, 5xx,
connection, timeout), refuses, or returns output that fails the schema, the stage's fallback
(`LLM_<STAGE>_FALLBACK_PROVIDER`, optional) is called once. So is a 400 that refused the content
after its one retry, and a request too large for the primary's limits (S-34.23). Configuration
problems (a missing key, 401, 404, any other 4xx) never fall back: another model would not fix
them.

An admin's "reprocess with…" (S-8.3) passes `override`, a provider for one run: it replaces the
primary and turns the fallback off, so the answer comes from the model that was asked for.

Before each attempt the router takes room from the provider's shared rate limiter (S-17.2,
`app.llm.ratelimit`), waiting briefly if needed. When the limiter has no room in time it raises
`RateLimited` (a 429 that was never sent): that falls back like a 429, writes no `llm_calls` row,
and the pipeline puts the job back on the queue.

Every attempt writes one `llm_calls` row, in its own transaction, with its status, tokens,
latency and cost in USD and AED. The row never holds the prompt or the output, only names, counts,
our own error messages, and the provider's error code and short reason (S-34.23).
"""

import logging
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import cache
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import CallProvider, Provider, Settings, Stage, get_settings
from app.db import get_sessionmaker, user_session
from app.llm.base import (
    ChatMessage,
    ContentRefused,
    ImageInput,
    JsonSchema,
    LLMConfigError,
    LLMError,
    LLMProvider,
    LLMProviderError,
    LLMRefusalError,
    RequestTooLarge,
    SchemaValidationError,
    Usage,
    elapsed_ms,
)
from app.llm.ratelimit import RateLimiter, estimate_tokens, limiter_for
from app.models import LLMCall, LLMCallStatus

log = logging.getLogger(__name__)

_MILLION = Decimal(1_000_000)
_COST_PLACES = Decimal("0.000001")

ProviderFactory = Callable[[CallProvider], LLMProvider]
SessionFactory = Callable[[uuid.UUID | None], AbstractContextManager[Session]]
Route = tuple[CallProvider, str]  # provider and deployment name
FAKE_ROUTE: Route = ("fake", "fake")  # LLM_FAKE (S-36.11)


@dataclass(frozen=True)
class CallContext:
    """Who and what a call is for, for the `llm_calls` row. `user_id` None is a system call."""

    user_id: uuid.UUID | None
    document_id: uuid.UUID | None = None
    prompt_version: str | None = None


def call_cost(
    settings: Settings, model: str, input_tokens: int, output_tokens: int
) -> Decimal | None:
    """USD cost of a call from LLM_PRICES, or None when the deployment has no price."""
    price = settings.llm_prices.get(model)
    if price is None:
        return None
    total = (price.input * input_tokens + price.output * output_tokens) / _MILLION
    return total.quantize(_COST_PLACES)


def should_fall_back(exc: BaseException) -> bool:
    """Whether a primary failure is worth one try on the fallback model."""
    if isinstance(exc, LLMRefusalError | SchemaValidationError):
        return True
    if isinstance(exc, ContentRefused | RequestTooLarge):
        return True  # the other model may take it (S-34.23)
    if isinstance(exc, LLMProviderError):
        code = exc.status_code
        return code is None or code == 429 or code >= 500  # retries already exhausted
    return False  # LLMConfigError, and anything unexpected


class StageRouter:
    """The models of one stage: its primary and, if set, its fallback."""

    def __init__(
        self,
        stage: Stage,
        *,
        settings: Settings | None = None,
        providers: ProviderFactory | None = None,
        sessions: SessionFactory | None = None,
        override: Provider | None = None,
        limiter: RateLimiter | None = None,
    ) -> None:
        self.stage = stage
        self.override = override
        self._settings = settings or get_settings()
        self._limiter = limiter or limiter_for(self._settings)
        self._providers = providers or _default_provider
        self._sessions = sessions or call_log_session

    @property
    def primary(self) -> Route:
        if self._settings.llm_fake:  # the e2e stack: never a real model, overrides included
            return FAKE_ROUTE
        if self.override is not None:
            return self.override, self._settings.deployment(self.override, self.stage)
        return self._settings.stage_model(self.stage)

    @property
    def fallback(self) -> Route | None:
        if self.override is not None or self._settings.llm_fake:
            return None
        return self._settings.stage_fallback(self.stage)

    def complete_structured(
        self,
        system: str,
        messages: Sequence[ChatMessage],
        images: Sequence[ImageInput],
        schema: JsonSchema,
        schema_name: str,
        *,
        context: CallContext,
    ) -> tuple[dict[str, Any], Usage]:
        """Call the primary, then the fallback once if the primary's failure allows it. Raises
        the last attempt's error when no attempt succeeds."""
        request = (system, messages, images, schema, schema_name)
        fallback = self.fallback
        try:
            return self._attempt(self.primary, request, context, is_fallback=False)
        except Exception as exc:
            if fallback is None or not should_fall_back(exc):
                raise
            log.warning(
                "%s: %s %s failed (%s); trying fallback %s %s",
                self.stage.value,
                *self.primary,
                type(exc).__name__,
                *fallback,
            )
        return self._attempt(fallback, request, context, is_fallback=True)

    def _attempt(
        self,
        route: Route,
        request: tuple[str, Sequence[ChatMessage], Sequence[ImageInput], JsonSchema, str],
        context: CallContext,
        *,
        is_fallback: bool,
    ) -> tuple[dict[str, Any], Usage]:
        provider_name, model = route
        system, messages, images, schema, schema_name = request
        reserved = self._limiter.acquire(provider_name, estimate_tokens(system, messages, images))
        row = LLMCall(
            user_id=context.user_id,
            document_id=context.document_id,
            stage=self.stage.value,
            provider=provider_name,
            model=model,
            schema_name=schema_name,
            prompt_version=context.prompt_version,
            is_fallback=is_fallback,
        )
        started = time.monotonic()
        try:
            provider = self._providers(provider_name)
            data, usage = provider.complete_structured(
                self.stage, system, messages, images, schema, schema_name, model=model
            )
        except LLMError as exc:
            row.status = _status(exc)
            row.error = str(exc)[:500]
            if isinstance(exc, LLMProviderError):
                row.http_status = exc.status_code
                row.error_code = exc.error_code
            self._settle(provider_name, reserved, exc.usage)
            self._finish(row, exc.usage, elapsed_ms(started))
            raise
        except Exception as exc:
            row.status = LLMCallStatus.ERROR
            row.error = f"unexpected {type(exc).__name__}"  # its message may quote content
            self._finish(row, None, elapsed_ms(started))
            raise
        row.status = LLMCallStatus.OK
        self._settle(provider_name, reserved, usage)
        cost = self._finish(row, usage, usage.latency_ms)
        return data, replace(usage, cost_usd=cost)

    def _settle(self, provider: CallProvider, reserved: int, usage: Usage | None) -> None:
        """Count the call's real tokens against the provider's limit. A failed call without usage
        keeps its estimate."""
        if usage is not None:
            self._limiter.settle(provider, reserved, usage.input_tokens + usage.output_tokens)

    def _finish(self, row: LLMCall, usage: Usage | None, latency_ms: int) -> Decimal | None:
        """Fill in tokens and cost, write the row, and return the cost in USD."""
        cost = None
        row.latency_ms = latency_ms
        if usage is not None:
            row.attempts = usage.attempts
            row.input_tokens = usage.input_tokens
            row.output_tokens = usage.output_tokens
            if usage.provider == "fake":  # LLM_FAKE: nothing was sent, nothing is paid
                cost = Decimal(0).quantize(_COST_PLACES)
            else:
                cost = call_cost(self._settings, row.model, usage.input_tokens, usage.output_tokens)
            if cost is None:
                _warn_no_price(row.model)
            else:
                rate = self._settings.usd_aed_rate
                row.cost_usd = cost
                row.cost_aed = (cost * rate).quantize(_COST_PLACES)
                row.usd_aed_rate = rate
        self._write(row)
        return cost

    def _write(self, row: LLMCall) -> None:
        # A lost log row must not throw away an answer that has been paid for.
        try:
            with self._sessions(row.user_id) as db:
                db.add(row)
                db.commit()
        except SQLAlchemyError as exc:
            log.error(
                "%s: could not write the llm_calls row (%s)", self.stage.value, type(exc).__name__
            )


def get_provider(stage: Stage, override: Provider | None = None) -> StageRouter:
    """The router for a stage, with the provider and deployments configured in settings, or with
    `override` as its only provider."""
    return StageRouter(stage, override=override)


@contextmanager
def call_log_session(user_id: uuid.UUID | None) -> Iterator[Session]:
    """A session for writing `llm_calls`: scoped to the user, or unscoped for a system call."""
    if user_id is None:
        with get_sessionmaker()() as session:
            yield session
    else:
        with user_session(user_id) as session:
            yield session


@cache
def _default_provider(name: CallProvider) -> LLMProvider:
    """One client per provider, built on first use (so an unused provider needs no keys)."""
    if name == "claude":
        from app.llm.claude_foundry import ClaudeFoundryProvider

        return ClaudeFoundryProvider()
    if name == "gpt":
        from app.llm.openai_foundry import GptFoundryProvider

        return GptFoundryProvider()
    if name == "fake":
        from app.llm.fake import FakeProvider

        return FakeProvider()
    raise LLMConfigError(f"unknown AI provider: {name}")


def _status(exc: LLMError) -> LLMCallStatus:
    if isinstance(exc, LLMRefusalError | ContentRefused):
        return LLMCallStatus.REFUSED
    if isinstance(exc, SchemaValidationError):
        return LLMCallStatus.INVALID_OUTPUT
    if isinstance(exc, LLMConfigError):
        return LLMCallStatus.CONFIG_ERROR
    return LLMCallStatus.ERROR


_unpriced: set[str] = set()


def _warn_no_price(model: str) -> None:
    if model not in _unpriced:
        _unpriced.add(model)
        log.warning(
            "no price for deployment %s in LLM_PRICES: its calls are logged without cost", model
        )

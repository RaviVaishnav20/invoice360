"""Model routing, fallback and the llm_calls log (S-4.3). Providers are fakes or a mocked HTTP
transport: no real AI calls. Rows are written to the test database as app_user."""

import hashlib
import logging
import uuid
from contextlib import AbstractContextManager
from decimal import Decimal
from typing import Any, cast

import httpx2
import pytest
from pydantic import AnyHttpUrl, SecretStr
from sqlalchemy import CursorResult, Engine, delete, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import CallProvider, ModelPrice, Provider, Settings, Stage, get_settings
from app.db import get_sessionmaker, user_session
from app.llm import (
    ChatMessage,
    ContentRefused,
    LLMConfigError,
    LLMError,
    LLMProvider,
    LLMProviderError,
    LLMRefusalError,
    RequestTooLarge,
    SchemaValidationError,
    Usage,
)
from app.llm.claude_foundry import ClaudeFoundryProvider
from app.llm.router import CallContext, StageRouter, call_cost, get_provider
from app.models import Document, LLMCall
from tests.helpers import make_user
from tests.isolation import assert_isolated

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"merchant": {"type": "string"}},
    "required": ["merchant"],
    "additionalProperties": False,
}
GOOD = {"merchant": "Carrefour"}
MESSAGES: list[ChatMessage] = [{"role": "user", "content": "Read this receipt."}]
PRICES = {
    "claude-sonnet-t": ModelPrice(input=Decimal(3), output=Decimal(15)),
    "gpt-t": ModelPrice(input=Decimal("2.5"), output=Decimal(10)),
}

Outcome = tuple[int, int] | LLMError | Exception  # (input, output) tokens, or what to raise


class FakeProvider(LLMProvider):
    """Plays scripted outcomes and records the model each call asked for."""

    def __init__(self, name: Provider, *outcomes: Outcome) -> None:
        self.name = name  # type: ignore[misc]  # a ClassVar on real providers
        self.outcomes = list(outcomes)
        self.models: list[str | None] = []

    def complete_structured(
        self,
        stage: Stage,
        system: str,
        messages: Any,
        images: Any,
        schema: Any,
        schema_name: str,
        *,
        model: str | None = None,
    ) -> tuple[dict[str, Any], Usage]:
        self.models.append(model)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        tokens_in, tokens_out = outcome
        return dict(GOOD), Usage(self.name, model or "", tokens_in, tokens_out, 12, 1)


def _usage(provider: Provider, model: str, tokens_in: int, tokens_out: int) -> Usage:
    return Usage(provider, model, tokens_in, tokens_out, 30, 1)


def _with_usage(exc: LLMError, usage: Usage) -> LLMError:
    exc.usage = usage
    return exc


@pytest.fixture
def settings() -> Settings:
    return get_settings().model_copy(
        update={
            "claude_deployment_small": "claude-haiku-t",
            "claude_deployment_mid": "claude-sonnet-t",
            "gpt_deployment_small": "gpt-mini-t",
            "gpt_deployment_mid": "gpt-t",
            "llm_extract_provider": "claude",
            "llm_extract_model_class": "mid",
            "llm_extract_fallback_provider": "gpt",
            "llm_extract_fallback_model_class": None,
            "llm_triage_provider": "gpt",
            "llm_triage_model_class": "small",
            "llm_triage_fallback_provider": None,
            "llm_prices": PRICES,
            "usd_aed_rate": Decimal("3.6725"),
        }
    )


def _router(
    settings: Settings,
    stage: Stage,
    claude: FakeProvider | LLMProvider | None = None,
    gpt: FakeProvider | LLMProvider | None = None,
) -> StageRouter:
    def providers(name: CallProvider) -> LLMProvider:
        provider = claude if name == "claude" else gpt
        if provider is None:
            raise LLMConfigError(f"{name} is not configured in this test")
        return provider

    return StageRouter(stage, settings=settings, providers=providers)


def _call(router: StageRouter, context: CallContext) -> tuple[dict[str, Any], Usage]:
    return router.complete_structured(
        "You read receipts.", MESSAGES, [], SCHEMA, "receipt", context=context
    )


def _rows(owner_engine: Engine) -> list[Any]:
    """Every llm_calls row, read as app_owner (sees all), oldest first."""
    with owner_engine.connect() as conn:
        return list(conn.execute(text("SELECT * FROM llm_calls ORDER BY created_at, is_fallback")))


@pytest.fixture
def user_id(db: Session) -> uuid.UUID:
    return make_user(db).id


# --- Cost ---------------------------------------------------------------------------------------


def test_call_cost_uses_the_price_per_million_tokens(settings: Settings) -> None:
    # 1,500 in at $3/M + 40 out at $15/M = $0.0045 + $0.0006
    assert call_cost(settings, "claude-sonnet-t", 1500, 40) == Decimal("0.005100")
    assert call_cost(settings, "gpt-t", 1_000_000, 1_000_000) == Decimal("12.500000")
    assert call_cost(settings, "unpriced", 1500, 40) is None


def test_prices_are_read_from_json_in_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PRICES", '{"my-sonnet": {"input": 3, "output": 15.5}}')
    get_settings.cache_clear()
    try:
        prices = get_settings().llm_prices
    finally:
        get_settings.cache_clear()
    assert prices == {"my-sonnet": ModelPrice(input=Decimal(3), output=Decimal("15.5"))}


# --- Routing ------------------------------------------------------------------------------------


def test_router_picks_provider_and_deployment_per_stage(
    settings: Settings, clean_state: None
) -> None:
    claude, gpt = FakeProvider("claude", (10, 1)), FakeProvider("gpt", (10, 1))
    context = CallContext(user_id=None)

    _, extract_usage = _call(_router(settings, Stage.EXTRACT, claude, gpt), context)
    _, triage_usage = _call(_router(settings, Stage.TRIAGE, claude, gpt), context)

    assert (extract_usage.provider, claude.models) == ("claude", ["claude-sonnet-t"])
    assert (triage_usage.provider, gpt.models) == ("gpt", ["gpt-mini-t"])


def test_env_switches_a_stages_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_EXTRACT_PROVIDER", "gpt")
    monkeypatch.setenv("LLM_EXTRACT_MODEL_CLASS", "small")
    monkeypatch.setenv("GPT_DEPLOYMENT_SMALL", "env-gpt-mini")
    monkeypatch.setenv("LLM_EXTRACT_FALLBACK_PROVIDER", "claude")
    monkeypatch.setenv("LLM_EXTRACT_FALLBACK_MODEL_CLASS", "strong")
    monkeypatch.setenv("CLAUDE_DEPLOYMENT_STRONG", "env-opus")
    monkeypatch.delenv("LLM_TRIAGE_FALLBACK_PROVIDER", raising=False)
    get_settings.cache_clear()
    try:
        extract, triage = get_provider(Stage.EXTRACT), get_provider(Stage.TRIAGE)
        assert extract.primary == ("gpt", "env-gpt-mini")
        assert extract.fallback == ("claude", "env-opus")
        assert triage.fallback is None
    finally:
        get_settings.cache_clear()


def test_fallback_model_class_defaults_to_the_stages_class(settings: Settings) -> None:
    assert _router(settings, Stage.EXTRACT).fallback == ("gpt", "gpt-t")  # mid, like extract


# --- The llm_calls row --------------------------------------------------------------------------


def test_a_mocked_call_writes_one_row_with_its_cost(
    settings: Settings, user_id: uuid.UUID, owner_engine: Engine
) -> None:
    claude = FakeProvider("claude", (1500, 40))
    context = CallContext(user_id=user_id, prompt_version="extract/v1")

    data, usage = _call(_router(settings, Stage.EXTRACT, claude), context)

    assert data == GOOD
    assert usage.cost_usd == Decimal("0.005100")
    [row] = _rows(owner_engine)
    assert row.user_id == user_id
    assert (row.stage, row.provider, row.model) == ("extract", "claude", "claude-sonnet-t")
    assert (row.schema_name, row.prompt_version) == ("receipt", "extract/v1")
    assert (row.status, row.is_fallback, row.error, row.http_status) == ("ok", False, None, None)
    assert (row.input_tokens, row.output_tokens, row.attempts, row.latency_ms) == (1500, 40, 1, 12)
    assert row.cost_usd == Decimal("0.005100")
    assert row.usd_aed_rate == Decimal("3.672500")
    assert row.cost_aed == Decimal("0.018730")  # 0.0051 x 3.6725 = 0.01872975


def test_a_real_provider_over_a_mocked_transport_writes_rows(
    settings: Settings, user_id: uuid.UUID, owner_engine: Engine
) -> None:
    def tool_reply(data: object) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "id": "m",
                "type": "message",
                "role": "assistant",
                "model": "m",
                "content": [{"type": "tool_use", "id": "t", "name": "receipt", "input": data}],
                "stop_reason": "tool_use",
                "stop_sequence": None,
                "usage": {"input_tokens": 1000, "output_tokens": 20},
            },
        )

    replies = [tool_reply({"merchant": 42}), tool_reply(GOOD)]
    configured = settings.model_copy(
        update={
            "foundry_claude_endpoint": AnyHttpUrl("https://r.services.ai.azure.com/anthropic"),
            "foundry_claude_api_key": SecretStr("k"),
            "llm_extract_fallback_provider": None,
        }
    )
    client = httpx2.Client(transport=httpx2.MockTransport(lambda _: replies.pop(0)))
    claude = ClaudeFoundryProvider(configured, http_client=client)
    router = _router(configured, Stage.EXTRACT, claude)
    context = CallContext(user_id=user_id)

    with pytest.raises(SchemaValidationError):
        _call(router, context)
    _call(router, context)

    bad, good = _rows(owner_engine)
    assert (bad.status, bad.input_tokens, bad.cost_usd) == (
        "invalid_output",
        1000,
        Decimal("0.003300"),
    )
    assert "fails 'type'" in bad.error and "42" not in bad.error  # where it failed, not the value
    assert (good.status, good.model, good.cost_usd) == (
        "ok",
        "claude-sonnet-t",
        Decimal("0.003300"),
    )


def test_an_unpriced_deployment_is_logged_without_cost(
    settings: Settings, owner_engine: Engine, clean_state: None, caplog: pytest.LogCaptureFixture
) -> None:
    unpriced = settings.model_copy(update={"llm_prices": {}})
    with caplog.at_level(logging.WARNING, logger="app.llm.router"):
        _, usage = _call(
            _router(unpriced, Stage.EXTRACT, FakeProvider("claude", (10, 1))), CallContext(None)
        )
    assert usage.cost_usd is None
    [row] = _rows(owner_engine)
    assert (row.status, row.input_tokens, row.cost_usd, row.cost_aed) == ("ok", 10, None, None)
    assert "no price for deployment claude-sonnet-t" in caplog.text


def test_a_failed_log_write_keeps_the_answer(
    settings: Settings, clean_state: None, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(_: uuid.UUID | None) -> AbstractContextManager[Session]:
        raise OperationalError("INSERT", {}, Exception("database is down"))

    router = StageRouter(
        Stage.EXTRACT,
        settings=settings,
        providers=lambda _: FakeProvider("claude", (10, 1)),
        sessions=broken,
    )
    with caplog.at_level(logging.ERROR, logger="app.llm.router"):
        data, _ = _call(router, CallContext(None))
    assert data == GOOD
    assert "could not write the llm_calls row" in caplog.text


def test_unexpected_errors_are_logged_without_their_message(
    settings: Settings, owner_engine: Engine, clean_state: None
) -> None:
    claude = FakeProvider("claude", ValueError("Carrefour receipt text"))
    with pytest.raises(ValueError, match="Carrefour"):
        _call(
            _router(settings, Stage.EXTRACT, claude, FakeProvider("gpt", (1, 1))), CallContext(None)
        )
    [row] = _rows(owner_engine)  # no fallback for an unexpected error
    assert (row.status, row.error) == ("error", "unexpected ValueError")


# --- Fallback -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("failure", "status", "http_status", "input_tokens"),
    [
        (LLMProviderError("Claude returned HTTP 503", status_code=503), "error", 503, None),
        (LLMProviderError("Claude returned HTTP 429", status_code=429), "error", 429, None),
        (LLMProviderError("Could not reach Claude (APITimeoutError)"), "error", None, None),
        (
            _with_usage(LLMRefusalError("declined"), _usage("claude", "claude-sonnet-t", 900, 5)),
            "refused",
            None,
            900,
        ),
        (
            _with_usage(
                SchemaValidationError("receipt: merchant fails 'type'"),
                _usage("claude", "claude-sonnet-t", 800, 30),
            ),
            "invalid_output",
            None,
            800,
        ),
        (
            ContentRefused(
                "Claude returned HTTP 400: content_filter", status_code=400, error_code="x"
            ),
            "refused",
            400,
            None,
        ),
        (
            RequestTooLarge("Claude: 30 images; not sent", error_code="request_too_large"),
            "error",
            None,
            None,
        ),
    ],
    ids=[
        "exhausted_503",
        "exhausted_429",
        "timeout",
        "refusal",
        "invalid_output",
        "refused_400",
        "too_large",
    ],
)
def test_a_failing_primary_falls_back_once(
    settings: Settings,
    user_id: uuid.UUID,
    owner_engine: Engine,
    failure: LLMError,
    status: str,
    http_status: int | None,
    input_tokens: int | None,
) -> None:
    claude, gpt = FakeProvider("claude", failure), FakeProvider("gpt", (1200, 30))

    data, usage = _call(_router(settings, Stage.EXTRACT, claude, gpt), CallContext(user_id))

    assert data == GOOD
    assert (usage.provider, gpt.models) == ("gpt", ["gpt-t"])
    primary, fallback = _rows(owner_engine)
    assert (primary.provider, primary.is_fallback, primary.status) == ("claude", False, status)
    assert (primary.http_status, primary.input_tokens) == (http_status, input_tokens)
    if input_tokens is not None:  # the model answered: its tokens are costed
        assert primary.cost_usd is not None and primary.cost_usd > 0
    assert (fallback.provider, fallback.is_fallback, fallback.status) == ("gpt", True, "ok")
    # 1,200 in at $2.5/M + 30 out at $10/M = $0.003 + $0.0003
    assert fallback.cost_usd == Decimal("0.003300")


@pytest.mark.parametrize(
    "failure",
    [
        LLMProviderError("Claude returned HTTP 401", status_code=401),
        LLMProviderError("Claude returned HTTP 404", status_code=404),
        LLMProviderError("Claude returned HTTP 400", status_code=400),
        LLMConfigError("FOUNDRY_CLAUDE_API_KEY is not set"),
    ],
    ids=["401", "404", "400", "missing_key"],
)
def test_configuration_errors_never_fall_back(
    settings: Settings, owner_engine: Engine, clean_state: None, failure: LLMError
) -> None:
    claude, gpt = FakeProvider("claude", failure), FakeProvider("gpt", (1, 1))

    with pytest.raises(type(failure)):
        _call(_router(settings, Stage.EXTRACT, claude, gpt), CallContext(None))

    assert gpt.models == []
    [row] = _rows(owner_engine)
    expected = "config_error" if isinstance(failure, LLMConfigError) else "error"
    assert (row.status, row.is_fallback) == (expected, False)


def test_a_missing_provider_is_logged_as_a_config_error(
    settings: Settings, owner_engine: Engine, clean_state: None
) -> None:
    with pytest.raises(LLMConfigError):
        _call(
            _router(settings, Stage.EXTRACT, claude=None, gpt=FakeProvider("gpt", (1, 1))),
            CallContext(None),
        )
    [row] = _rows(owner_engine)
    assert (row.provider, row.status, row.latency_ms >= 0) == ("claude", "config_error", True)


def test_without_a_fallback_the_error_is_raised(
    settings: Settings, owner_engine: Engine, clean_state: None
) -> None:
    gpt = FakeProvider("gpt", LLMProviderError("GPT returned HTTP 503", status_code=503))
    with pytest.raises(LLMProviderError):
        _call(_router(settings, Stage.TRIAGE, gpt=gpt), CallContext(None))
    assert len(_rows(owner_engine)) == 1


def test_when_the_fallback_fails_too_its_error_is_raised(
    settings: Settings, owner_engine: Engine, clean_state: None
) -> None:
    claude = FakeProvider("claude", LLMProviderError("Claude returned HTTP 500", status_code=500))
    gpt = FakeProvider("gpt", LLMRefusalError("GPT declined"))

    with pytest.raises(LLMRefusalError, match="GPT declined"):
        _call(_router(settings, Stage.EXTRACT, claude, gpt), CallContext(None))

    assert [(r.provider, r.is_fallback, r.status) for r in _rows(owner_engine)] == [
        ("claude", False, "error"),
        ("gpt", True, "refused"),
    ]


def test_the_providers_error_code_and_reason_are_logged(
    settings: Settings, owner_engine: Engine, clean_state: None
) -> None:
    refused = ContentRefused(
        "GPT returned HTTP 400: invalid_prompt (invalid_request_error): Invalid prompt",
        status_code=400,
        error_code="invalid_prompt",
    )
    gpt = FakeProvider("gpt", refused)

    with pytest.raises(ContentRefused):
        _call(_router(settings, Stage.TRIAGE, gpt=gpt), CallContext(None))

    [row] = _rows(owner_engine)
    assert (row.status, row.http_status, row.error_code) == ("refused", 400, "invalid_prompt")
    assert row.error == str(refused)


# --- Isolation and system rows ------------------------------------------------------------------


def _make_call(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    row = LLMCall(
        user_id=user_id,
        stage="extract",
        provider="claude",
        model="claude-sonnet",
        schema_name="receipt",
        status="ok",
        latency_ms=10,
    )
    db.add(row)
    db.flush()
    return row.id


def test_llm_calls_are_isolated(clean_state: None) -> None:
    assert_isolated("llm_calls", _make_call)


def test_system_rows_are_seen_only_without_a_user_scope(user_id: uuid.UUID) -> None:
    with get_sessionmaker()() as system:
        system_row = _make_call_for(system, None)
        system.commit()
    with user_session(user_id) as db:
        user_row = _make_call(db, user_id)
        db.commit()

    with user_session(user_id) as db:
        assert set(db.scalars(select(LLMCall.id))) == {user_row}
        # A user can't write a system row, nor delete one.
        deleted = db.execute(delete(LLMCall).where(LLMCall.id == system_row))
        assert cast(CursorResult[Any], deleted).rowcount == 0
        with pytest.raises(Exception, match="row-level security"):
            _make_call_for(db, None)
        db.rollback()
    with get_sessionmaker()() as system:
        assert set(system.scalars(select(LLMCall.id))) == {system_row}
        # An unscoped session can't write a row for a user.
        with pytest.raises(Exception, match="row-level security"):
            _make_call(system, user_id)


def _make_call_for(db: Session, user_id: uuid.UUID | None) -> uuid.UUID:
    row = LLMCall(
        user_id=user_id,
        stage="generate_type",
        provider="claude",
        model="claude-opus",
        schema_name="type_draft",
        status="ok",
        latency_ms=10,
    )
    db.add(row)
    db.flush()
    return row.id


def test_deleting_a_document_keeps_its_call_costs(
    settings: Settings, user_id: uuid.UUID, owner_engine: Engine
) -> None:
    with user_session(user_id) as db:
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename="receipt.jpg",
            mime="image/jpeg",
            size_bytes=10,
            sha256=hashlib.sha256(b"x").hexdigest(),
        )
        db.add(document)
        db.commit()
        document_id = document.id

    _call(
        _router(settings, Stage.EXTRACT, FakeProvider("claude", (1500, 40))),
        CallContext(user_id=user_id, document_id=document_id),
    )
    assert _rows(owner_engine)[0].document_id == document_id

    with user_session(user_id) as db:
        db.execute(delete(Document).where(Document.id == document_id))
        db.commit()

    [row] = _rows(owner_engine)
    assert (row.user_id, row.document_id, row.cost_usd) == (user_id, None, Decimal("0.005100"))


def test_a_row_cannot_point_at_another_users_document(
    settings: Settings, user_id: uuid.UUID, db: Session
) -> None:
    other = make_user(db, email="other@example.com", name="Other").id
    with user_session(other) as session:
        document = Document(
            user_id=other,
            source_channel="upload",
            original_filename="x.jpg",
            mime="image/jpeg",
            size_bytes=1,
            sha256=hashlib.sha256(b"y").hexdigest(),
        )
        session.add(document)
        session.commit()
        foreign_document = document.id

    with user_session(user_id) as session:
        session.add(
            LLMCall(
                user_id=user_id,
                document_id=foreign_document,
                stage="extract",
                provider="claude",
                model="m",
                schema_name="receipt",
                status="ok",
                latency_ms=1,
            )
        )
        with pytest.raises(Exception, match="fk_llm_calls_document_id_documents"):
            session.commit()


def test_an_override_replaces_the_primary_and_skips_the_fallback(
    settings: Settings, user_id: uuid.UUID, owner_engine: Engine
) -> None:
    """ "Reprocess with…" (S-8.3): the chosen provider answers alone, even when it fails."""
    claude, gpt = FakeProvider("claude", (1000, 20)), FakeProvider("gpt", (1200, 30))
    router = StageRouter(
        Stage.EXTRACT,
        settings=settings,
        providers=lambda name: claude if name == "claude" else gpt,
        override="gpt",
    )
    assert (router.primary, router.fallback) == (("gpt", "gpt-t"), None)
    data, usage = _call(router, CallContext(user_id))
    assert (data, usage.provider, claude.models) == (GOOD, "gpt", [])
    [row] = _rows(owner_engine)
    assert (row.provider, row.model, row.is_fallback) == ("gpt", "gpt-t", False)

    failing = FakeProvider("gpt", LLMProviderError("GPT returned HTTP 503", status_code=503))
    router = StageRouter(
        Stage.EXTRACT,
        settings=settings,
        providers=lambda name: claude if name == "claude" else failing,
        override="gpt",
    )
    with pytest.raises(LLMProviderError):
        _call(router, CallContext(user_id))
    assert claude.models == []

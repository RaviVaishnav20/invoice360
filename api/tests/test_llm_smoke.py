"""`make smoke-llm` (S-4.4). Providers are fakes or a mocked HTTP transport: no real AI calls.
The llm_calls rows go to a recording session, not the database (the router's own tests cover
the table)."""

import io
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import AnyHttpUrl, SecretStr

from app.config import CallProvider, ModelPrice, Provider, Settings, Stage, get_settings
from app.llm import LLMConfigError, LLMProvider, LLMProviderError, Usage
from app.llm.base import check_request, validate_output
from app.llm.claude_foundry import ClaudeFoundryProvider
from app.llm.router import ProviderFactory, SessionFactory
from app.llm.smoke import SmokeError, explain, load_sample, main, run_provider
from app.models import LLMCall

EXPECTED = {"merchant": "Sample Cafe", "total": "57.75", "currency": "AED"}


class FakeProvider(LLMProvider):
    def __init__(self, name: Provider, outcome: Usage | Exception) -> None:
        self.name = name  # type: ignore[misc]  # a ClassVar on real providers
        self.outcome = outcome
        self.calls: list[dict[str, Any]] = []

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
        self.calls.append(
            {"stage": stage, "model": model, "images": images, "schema_name": schema_name}
        )
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return dict(EXPECTED), self.outcome


class RecordingSessions:
    """Stands in for the database: keeps the llm_calls rows the router writes."""

    def __init__(self) -> None:
        self.rows: list[LLMCall] = []

    def __call__(self, user_id: Any) -> Any:
        @contextmanager
        def session() -> Iterator[Any]:
            outer = self

            class _Session:
                def add(self, row: LLMCall) -> None:
                    outer.rows.append(row)

                def commit(self) -> None:
                    pass

            yield _Session()

        return session()


@pytest.fixture
def settings() -> Settings:
    return get_settings().model_copy(
        update={
            "claude_deployment_mid": "claude-sonnet-t",
            "claude_deployment_small": "claude-haiku-t",
            "gpt_deployment_mid": "gpt-t",
            "llm_extract_provider": "claude",
            "llm_extract_model_class": "mid",
            "llm_extract_fallback_provider": "gpt",
            "llm_prices": {"claude-sonnet-t": ModelPrice(input=Decimal(3), output=Decimal(15))},
            "usd_aed_rate": Decimal("3.6725"),
        }
    )


def _factory(**providers: LLMProvider) -> ProviderFactory:
    def make(name: CallProvider) -> LLMProvider:
        if name not in providers:
            raise LLMConfigError(f"FOUNDRY_{name.upper()}_ENDPOINT is not set (see .env.example)")
        return providers[name]

    return make


def _run(
    argv: list[str], settings: Settings, providers: ProviderFactory, sessions: SessionFactory
) -> tuple[int, str]:
    out = io.StringIO()
    code = main(argv, settings=settings, providers=providers, sessions=sessions, out=out)
    return code, out.getvalue()


# --- The bundled sample -------------------------------------------------------------------------


def test_bundled_sample_loads_and_its_schema_is_sendable(settings: Settings) -> None:
    sample = load_sample(settings.schemas_path)

    check_request([{"role": "user", "content": sample.user}], sample.schema, "smoke_receipt")
    assert sample.image.media_type == "image/png"
    assert sample.image.data.startswith(b"\x89PNG")
    assert len(sample.image.data) < 50_000  # small: the smoke test should cost next to nothing
    assert validate_output(dict(EXPECTED), sample.schema, "smoke_receipt") == EXPECTED


def test_missing_sample_folder_names_schemas_path(tmp_path: Path) -> None:
    with pytest.raises(SmokeError, match="SCHEMAS_PATH"):
        load_sample(tmp_path)


def test_missing_sample_folder_stops_with_exit_1(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _ = _run(
        [], settings.model_copy(update={"schemas_path": tmp_path}), _factory(), RecordingSessions()
    )
    assert code == 1
    assert "SCHEMAS_PATH" in capsys.readouterr().err


# --- Running the providers ----------------------------------------------------------------------


def test_all_prints_json_tokens_latency_and_cost_for_each_provider(settings: Settings) -> None:
    claude = FakeProvider("claude", Usage("claude", "claude-sonnet-t", 1500, 40, 2310, 1))
    gpt = FakeProvider("gpt", Usage("gpt", "gpt-t", 900, 30, 1200, 2))
    sessions = RecordingSessions()

    code, out = _run([], settings, _factory(claude=claude, gpt=gpt), sessions)

    assert code == 0
    assert "claude · claude-sonnet-t" in out
    assert "gpt · gpt-t" in out
    assert out.count('"merchant": "Sample Cafe"') == 2
    # 1,500 in at $3/M + 40 out at $15/M = $0.0051 = AED 0.01873 (0.0051 x 3.6725)
    assert "Tokens 1,500 in / 40 out · 2.31 s · 1 attempt · AED 0.018730 (USD 0.005100)" in out
    assert "Tokens 900 in / 30 out · 1.20 s · 2 attempts · cost unknown: add 'gpt-t'" in out
    assert "2 of 2 answered with valid JSON." in out
    # Each provider is tried on its own: the stage's fallback is never called.
    assert len(claude.calls) == len(gpt.calls) == 1
    assert [(r.provider, r.prompt_version, r.schema_name, r.status) for r in sessions.rows] == [
        ("claude", "smoke/v1", "smoke_receipt", "ok"),
        ("gpt", "smoke/v1", "smoke_receipt", "ok"),
    ]
    assert all(r.user_id is None and not r.is_fallback for r in sessions.rows)


@pytest.mark.parametrize("choice", ["openai", "gpt"])
def test_provider_openai_runs_only_gpt(settings: Settings, choice: str) -> None:
    gpt = FakeProvider("gpt", Usage("gpt", "gpt-t", 1, 1, 1, 1))

    code, out = _run(["--provider", choice], settings, _factory(gpt=gpt), RecordingSessions())

    assert code == 0
    assert "claude" not in out
    assert "1 of 1 answered" in out


def test_model_class_picks_that_deployment(settings: Settings) -> None:
    claude = FakeProvider("claude", Usage("claude", "claude-haiku-t", 1, 1, 1, 1))

    _run(
        ["--provider", "claude", "--model-class", "small"],
        settings,
        _factory(claude=claude),
        RecordingSessions(),
    )

    assert claude.calls[0]["model"] == "claude-haiku-t"
    assert claude.calls[0]["stage"] is Stage.EXTRACT
    assert len(claude.calls[0]["images"]) == 1


def test_one_failing_provider_fails_the_run_but_the_other_still_reports(
    settings: Settings,
) -> None:
    claude = FakeProvider("claude", Usage("claude", "claude-sonnet-t", 1, 1, 1, 1))

    code, out = _run([], settings, _factory(claude=claude), RecordingSessions())

    assert code == 1
    assert '"merchant": "Sample Cafe"' in out
    assert "gpt · gpt-t\n  Failed: FOUNDRY_GPT_ENDPOINT is not set" in out
    assert "1 of 2 answered" in out


def test_unknown_provider_is_rejected(settings: Settings) -> None:
    with pytest.raises(SystemExit):
        main(["--provider", "gemini"], settings=settings)


# --- Clear messages for bad setup ---------------------------------------------------------------


def _claude_answering(settings: Settings, status: int) -> ClaudeFoundryProvider:
    configured = settings.model_copy(
        update={
            "foundry_claude_endpoint": AnyHttpUrl("https://r.services.ai.azure.com/anthropic"),
            "foundry_claude_api_key": SecretStr("bad-key"),
        }
    )
    reply = httpx2.Response(status, json={"error": {"type": "error", "message": "no"}})
    client = httpx2.Client(transport=httpx2.MockTransport(lambda _: reply))
    return ClaudeFoundryProvider(configured, http_client=client, sleep=lambda _: None)


def test_bad_key_names_the_key_variable(settings: Settings) -> None:
    claude = _claude_answering(settings, 401)
    sample = load_sample(settings.schemas_path)

    result = run_provider(
        "claude", sample, settings, providers=_factory(claude=claude), sessions=RecordingSessions()
    )

    assert result.error is not None
    assert "key was refused (HTTP 401)" in result.error
    assert "FOUNDRY_CLAUDE_API_KEY" in result.error
    assert "bad-key" not in result.error


def test_missing_deployment_names_the_deployment_variable(settings: Settings) -> None:
    claude = _claude_answering(settings, 404)
    sample = load_sample(settings.schemas_path)

    result = run_provider(
        "claude", sample, settings, providers=_factory(claude=claude), sessions=RecordingSessions()
    )

    assert result.error is not None
    assert "No deployment named 'claude-sonnet-t' (HTTP 404)" in result.error
    assert "CLAUDE_DEPLOYMENT_MID" in result.error


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (403, "FOUNDRY_GPT_API_KEY"),
        (None, "Check FOUNDRY_GPT_ENDPOINT"),
        (429, "try again later"),
        (503, "try again later"),
        (400, "check GPT_DEPLOYMENT_SMALL"),
    ],
)
def test_explain_provider_errors(status: int | None, expected: str) -> None:
    exc = LLMProviderError("GPT returned an error", status_code=status)
    assert expected in explain(exc, "gpt", "gpt-mini", "small")

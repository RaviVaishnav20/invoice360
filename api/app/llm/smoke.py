"""`make smoke-llm`: check that the Foundry deployments answer (S-4.4).

    python -m app.llm.smoke [--provider claude|openai|all] [--model-class small|mid|strong]

Sends the bundled sample receipt (`schemas/smoke/v1/`) with a three-field schema (merchant, total,
currency) to each chosen provider and prints the JSON it returns, tokens, latency and cost. The
deployment is the provider's deployment for the extract stage's model class, or `--model-class`.

Calls go through the stage router like any other, so each one writes an `llm_calls` row (stage
`extract`, schema `smoke_receipt`, prompt version `smoke/v1`, no user). The fallback is never
used: the point is to test each provider on its own. Exits 1 if any provider fails.

The sample is a made-up receipt, so printing the model's output is safe.
"""

import argparse
import json
import logging
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, TextIO, get_args

from app.config import ModelClass, Provider, Settings, SettingsError, Stage, get_settings
from app.llm.base import (
    ChatMessage,
    ImageInput,
    JsonSchema,
    LLMConfigError,
    LLMError,
    LLMProviderError,
    Usage,
)
from app.llm.router import CallContext, ProviderFactory, SessionFactory, StageRouter

PROMPT_DIR = Path("smoke") / "v1"
PROMPT_VERSION = "smoke/v1"
SCHEMA_NAME = "smoke_receipt"
STAGE = Stage.EXTRACT

# What `--provider` accepts; "openai" is the vendor's name for our "gpt" provider.
PROVIDER_CHOICES: dict[str, tuple[Provider, ...]] = {
    "claude": ("claude",),
    "openai": ("gpt",),
    "gpt": ("gpt",),
    "all": ("claude", "gpt"),
}
_COST_PLACES = Decimal("0.000001")


class SmokeError(Exception):
    """A setup problem that stops the whole run (settings, missing sample files)."""


@dataclass(frozen=True)
class Sample:
    system: str
    user: str
    schema: JsonSchema
    image: ImageInput


@dataclass(frozen=True)
class Result:
    provider: Provider
    model: str
    data: dict[str, Any] | None = None
    usage: Usage | None = None
    error: str | None = None


def load_sample(schemas_path: Path) -> Sample:
    """The prompt, schema and receipt image in `<schemas_path>/smoke/v1/`."""
    folder = schemas_path / PROMPT_DIR
    if not folder.is_dir():
        raise SmokeError(
            f"Sample folder {folder} not found. Run `make smoke-llm` (docker compose mounts the "
            "repo's schemas/ folder at /schemas), or set SCHEMAS_PATH to that folder."
        )
    try:
        return Sample(
            system=(folder / "system.md").read_text(encoding="utf-8").strip(),
            user=(folder / "user.md").read_text(encoding="utf-8").strip(),
            schema=json.loads((folder / "schema.json").read_text(encoding="utf-8")),
            image=ImageInput(data=(folder / "receipt.png").read_bytes(), media_type="image/png"),
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise SmokeError(f"Could not read the sample in {folder}: {exc}") from None


def run_provider(
    provider: Provider,
    sample: Sample,
    settings: Settings,
    model_class: ModelClass | None = None,
    *,
    providers: ProviderFactory | None = None,
    sessions: SessionFactory | None = None,
) -> Result:
    """Send the sample to one provider, through the router so the call is logged and costed."""
    model_class = model_class or settings.llm_extract_model_class
    routed = settings.model_copy(
        update={
            "llm_extract_provider": provider,
            "llm_extract_model_class": model_class,
            "llm_extract_fallback_provider": None,
        }
    )
    router = StageRouter(STAGE, settings=routed, providers=providers, sessions=sessions)
    _, model = router.primary
    messages: list[ChatMessage] = [{"role": "user", "content": sample.user}]
    try:
        data, usage = router.complete_structured(
            sample.system,
            messages,
            [sample.image],
            sample.schema,
            SCHEMA_NAME,
            context=CallContext(user_id=None, prompt_version=PROMPT_VERSION),
        )
    except LLMError as exc:
        return Result(provider, model, error=explain(exc, provider, model, model_class))
    return Result(provider, model, data=data, usage=usage)


def explain(exc: LLMError, provider: Provider, model: str, model_class: ModelClass) -> str:
    """A message that says what to fix, naming the .env variables involved."""
    prefix = f"FOUNDRY_{provider.upper()}"
    deployment_var = f"{provider.upper()}_DEPLOYMENT_{model_class.upper()}"
    if isinstance(exc, LLMConfigError):
        return str(exc)
    if isinstance(exc, LLMProviderError):
        code = exc.status_code
        if code in (401, 403):
            return (
                f"The key was refused (HTTP {code}). Check {prefix}_API_KEY, and that it "
                f"belongs to the resource in {prefix}_ENDPOINT."
            )
        if code == 404:
            return (
                f"No deployment named '{model}' (HTTP 404). Check {deployment_var} against the "
                f"deployment names in Foundry, and the path in {prefix}_ENDPOINT."
            )
        if code is None:
            return f"{exc}. Check {prefix}_ENDPOINT and your network connection."
        if code == 429 or code >= 500:
            return f"{exc}, after every retry. The service is busy or down; try again later."
        return f"{exc}. The deployment rejected the request; check {deployment_var}."
    return str(exc)  # a refusal, or output that fails the schema


def report(result: Result, settings: Settings, out: TextIO) -> None:
    print(f"\n{result.provider} · {result.model}", file=out)
    if result.error is not None or result.data is None or result.usage is None:
        print(f"  Failed: {result.error}", file=out)
        return
    body = json.dumps(result.data, indent=2, ensure_ascii=False)
    print("  " + body.replace("\n", "\n  "), file=out)
    usage = result.usage
    attempts = "1 attempt" if usage.attempts == 1 else f"{usage.attempts} attempts"
    print(
        f"  Tokens {usage.input_tokens:,} in / {usage.output_tokens:,} out · "
        f"{usage.latency_ms / 1000:.2f} s · {attempts} · {_cost(usage, settings)}",
        file=out,
    )


def _cost(usage: Usage, settings: Settings) -> str:
    if usage.cost_usd is None:
        return f"cost unknown: add '{usage.model}' to LLM_PRICES"
    aed = (usage.cost_usd * settings.usd_aed_rate).quantize(_COST_PLACES)
    return f"AED {aed} (USD {usage.cost_usd})"


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    providers: ProviderFactory | None = None,
    sessions: SessionFactory | None = None,
    out: TextIO = sys.stdout,
) -> int:
    parser = argparse.ArgumentParser(
        prog="make smoke-llm", description="Check that the Foundry deployments answer."
    )
    parser.add_argument("--provider", choices=PROVIDER_CHOICES, default="all")
    parser.add_argument("--model-class", choices=get_args(ModelClass), default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="  %(levelname)s %(name)s: %(message)s")

    try:
        settings = settings or get_settings()
        sample = load_sample(settings.schemas_path)
    except (SettingsError, SmokeError) as exc:
        print(f"Smoke test can't start.\n{exc}", file=sys.stderr)
        return 1

    model_class: ModelClass = args.model_class or settings.llm_extract_model_class
    print(f"Smoke test: sample receipt ({PROMPT_VERSION}), model class {model_class}", file=out)
    results = [
        run_provider(name, sample, settings, model_class, providers=providers, sessions=sessions)
        for name in PROVIDER_CHOICES[args.provider]
    ]
    for result in results:
        report(result, settings, out)
    passed = sum(r.error is None for r in results)
    print(f"\n{passed} of {len(results)} answered with valid JSON.", file=out)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())

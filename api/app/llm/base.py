"""The provider interface for structured AI calls (architecture §14).

Pipeline code asks for JSON that matches a schema and never depends on a vendor SDK:

    data, usage = provider.complete_structured(
        stage=Stage.EXTRACT, system=..., messages=[{"role": "user", "content": ...}],
        images=[ImageInput(data=png_bytes, media_type="image/png")],
        schema=schema, schema_name="invoice",
    )

`data` has always passed `validate_output` against `schema`. Error messages never contain the
model's output or the document's contents, only paths and rule names, so they are safe to log.
"""

import re
import time
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, ClassVar, Literal, TypedDict

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from app.config import Provider, Stage

JsonSchema = dict[str, Any]
ImageMediaType = Literal["image/jpeg", "image/png", "image/gif", "image/webp"]

# Tool and schema names: what both vendors accept as a function name.
_SCHEMA_NAME = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


class LLMError(Exception):
    """Base class for every AI-layer error.

    `usage` is set when the model did answer (a refusal, or output that fails the schema), so the
    tokens it used can still be logged and costed.
    """

    usage: "Usage | None" = None


class LLMConfigError(LLMError):
    """The provider is not configured (endpoint, key) or was called with bad arguments."""


class LLMProviderError(LLMError):
    """The provider refused the request, or it kept failing after every retry."""

    def __init__(
        self, message: str, *, status_code: int | None = None, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after  # seconds the server (or our limiter) asked us to wait


class RateLimited(LLMProviderError):
    """Our own per-provider rate limiter has no room for the call within the wait allowed
    (S-17.2). Treated like a 429: the call was never sent."""

    def __init__(self, provider: str, retry_after: float) -> None:
        super().__init__(
            f"{provider}: rate limit reached, next room in {retry_after:.1f}s",
            status_code=429,
            retry_after=retry_after,
        )


class LLMRefusalError(LLMError):
    """The model declined to answer (for example a safety refusal)."""


class SchemaValidationError(LLMError):
    """The model's output is missing or does not match the schema."""


class ChatMessage(TypedDict):
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class ImageInput:
    """One image to send with the last user message. `data` is the raw file bytes.

    `label`, when given, is sent as a text block just before the image (e.g. "Part 2 of 3"), so
    the model knows which image is which.
    """

    data: bytes
    media_type: ImageMediaType
    label: str | None = None


@dataclass(frozen=True)
class Usage:
    """What one `complete_structured` call used. `latency_ms` covers every attempt."""

    provider: Provider
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    attempts: int
    cost_usd: Decimal | None = None  # set by the router from LLM_PRICES


class LLMProvider(ABC):
    name: ClassVar[Provider]

    @abstractmethod
    def complete_structured(
        self,
        stage: Stage,
        system: str,
        messages: Sequence[ChatMessage],
        images: Sequence[ImageInput],
        schema: JsonSchema,
        schema_name: str,
        *,
        model: str | None = None,
    ) -> tuple[dict[str, Any], Usage]:
        """Ask the stage's model for one JSON object matching `schema`. `model` (a deployment
        name) overrides the stage's configured deployment, e.g. for a fallback.

        Raises `SchemaValidationError` if the output doesn't match, `LLMRefusalError` if the model
        declines, `LLMProviderError` if the call fails, and `LLMConfigError` on bad setup.
        """


def check_request(messages: Sequence[ChatMessage], schema: JsonSchema, schema_name: str) -> None:
    """Fail fast, before any network call, on arguments no provider can send."""
    if not _SCHEMA_NAME.fullmatch(schema_name):
        raise LLMConfigError("schema_name must be 1-64 letters, digits, '_' or '-'")
    if not messages or messages[-1]["role"] != "user":
        raise LLMConfigError("messages must end with a user message")
    if schema.get("type") != "object":
        raise LLMConfigError("schema must describe an object (type: object)")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise LLMConfigError(
            f"schema {schema_name} is not a valid JSON schema: {exc.message}"
        ) from None


def validate_output(data: object, schema: JsonSchema, schema_name: str) -> dict[str, Any]:
    """Return `data` if it matches `schema`, else raise `SchemaValidationError`.

    The message lists where and which rule failed, never the offending values, which come from
    the user's document.
    """
    if not isinstance(data, dict):
        raise SchemaValidationError(f"{schema_name}: output is not a JSON object")
    errors = sorted(
        Draft202012Validator(schema).iter_errors(data), key=lambda e: list(e.absolute_path)
    )
    if errors:
        problems = "; ".join(
            f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'} fails '{e.validator}'"
            for e in errors[:10]
        )
        raise SchemaValidationError(f"{schema_name}: {problems}")
    return data


def elapsed_ms(started: float) -> int:
    """Milliseconds since `started` (a `time.monotonic()` value)."""
    return round((time.monotonic() - started) * 1000)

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

import io
import math
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, ClassVar, Literal, TypedDict

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from PIL import Image, UnidentifiedImageError

from app.config import CallProvider, Stage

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
    """The provider refused the request, or it kept failing after every retry.

    `error_code` is the provider's own code for it when the reply had one (e.g. `invalid_prompt`,
    `content_filter`, `invalid_request_error`), short and safe to log (S-34.23).
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after  # seconds the server (or our limiter) asked us to wait
        self.error_code = error_code


class ContentRefused(LLMProviderError):
    """An HTTP 400 saying the provider refused the content (a safety flag or a content filter),
    still refused after one retry (S-34.23). Not a request we built wrong: the same request often
    goes through on another try, or on the other provider, so it falls back."""


class RequestTooLarge(LLMProviderError):
    """The request breaks one of the provider's limits (image count or size, request bytes) and
    was never sent (S-34.23). The other provider's limits may allow it, so it falls back."""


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

    provider: CallProvider
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    attempts: int
    cost_usd: Decimal | None = None  # set by the router from LLM_PRICES


class LLMProvider(ABC):
    name: ClassVar[CallProvider]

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


@dataclass(frozen=True)
class ProviderLimits:
    """What one provider accepts in a request (S-34.23). Sizes are as sent: images base64-encoded.

    `many_images` and `many_images_px`: past that many images, every image must fit in
    `many_images_px` on its longer side.
    """

    max_images: int
    max_image_px: int
    max_image_bytes: int
    max_request_bytes: int
    many_images: int | None = None
    many_images_px: int | None = None


_MB = 1024 * 1024


def base64_size(raw: int) -> int:
    return 4 * math.ceil(raw / 3)


def check_limits(
    provider: str,
    limits: ProviderLimits,
    system: str,
    messages: Sequence[ChatMessage],
    images: Sequence[ImageInput],
) -> None:
    """Raise `RequestTooLarge` when the request breaks one of `limits`, before it is sent. The
    reason names the limit and the image's number, never its content."""

    def refuse(reason: str) -> RequestTooLarge:
        return RequestTooLarge(f"{provider}: {reason}; not sent", error_code="request_too_large")

    if len(images) > limits.max_images:
        raise refuse(f"{len(images)} images, the most it accepts is {limits.max_images}")
    many = limits.many_images is not None and len(images) > limits.many_images
    size_cap = limits.max_image_px
    if many and limits.many_images_px is not None:
        size_cap = min(size_cap, limits.many_images_px)
    total = sum(len(t.encode("utf-8")) for t in (system, *(m["content"] for m in messages)))
    for number, image in enumerate(images, 1):
        encoded = base64_size(len(image.data))
        total += encoded
        if encoded > limits.max_image_bytes:
            raise refuse(
                f"image {number} is {encoded / _MB:.1f} MB encoded, "
                f"the most it accepts is {limits.max_image_bytes / _MB:.0f} MB"
            )
        longer = _longer_side(image.data)
        if longer is not None and longer > size_cap:
            rule = f" in a request with more than {limits.many_images} images" if many else ""
            raise refuse(
                f"image {number} is {longer} px, the most it accepts is {size_cap} px{rule}"
            )
    if total > limits.max_request_bytes:
        raise refuse(
            f"the request is {total / _MB:.1f} MB, "
            f"the most it accepts is {limits.max_request_bytes / _MB:.0f} MB"
        )


def _longer_side(data: bytes) -> int | None:
    """The image's longer side in pixels, from its header only; None if it can't be read (the
    provider then says so itself)."""
    try:
        with Image.open(io.BytesIO(data)) as picture:
            return max(picture.size)
    except (UnidentifiedImageError, OSError, ValueError):
        return None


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


# 400 codes that mean the provider refused the content rather than the request's form: Azure's
# prompt safety flag and its content filter (S-34.23).
REFUSED_CODES = frozenset({"invalid_prompt", "content_filter"})

# The provider's message is cut to this: enough to say why, too short to carry a page of text.
ERROR_MESSAGE_CHARS = 200


@dataclass(frozen=True)
class ProviderErrorDetail:
    """What a provider's error reply says, read from its JSON body (S-34.23).

    `code` is the most specific code given: Azure's `innererror.code` is kept apart, since its
    `ResponsibleAIPolicyViolation` says less than `content_filter`. `categories` are the content
    filter categories that were filtered (e.g. `hate`), never their text.
    """

    code: str | None = None
    type: str | None = None
    inner_code: str | None = None
    categories: tuple[str, ...] = ()
    message: str | None = None

    @property
    def refused(self) -> bool:
        return self.code in REFUSED_CODES or self.inner_code == "ResponsibleAIPolicyViolation"

    def describe(self) -> str:
        """A short reason for errors and `llm_calls.error`, e.g.
        `content_filter (ResponsibleAIPolicyViolation; filtered: hate): The response was…`."""
        head = self.code or self.type or "no error code"
        notes = [n for n in (self.inner_code, self.type if self.code else None) if n]
        if self.categories:
            notes.append("filtered: " + ", ".join(self.categories))
        text = head + (f" ({'; '.join(notes)})" if notes else "")
        if self.message:
            text += ": " + _one_line(self.message)[:ERROR_MESSAGE_CHARS]
        return text


def read_error_body(body: object) -> ProviderErrorDetail:
    """The code, type, inner code, filtered categories and message of an error reply, from
    either vendor's JSON body (`{"error": {...}}`, or the error object itself). Anything missing
    or of the wrong type is left out; this never raises."""
    error = body.get("error", body) if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return ProviderErrorDetail()
    inner = error.get("innererror")
    inner = inner if isinstance(inner, dict) else {}
    filters = inner.get("content_filter_result") or error.get("content_filter_result")
    categories: tuple[str, ...] = ()
    if isinstance(filters, dict):
        categories = tuple(
            sorted(
                name
                for name, result in filters.items()
                if isinstance(result, dict) and result.get("filtered") is True
            )
        )
    return ProviderErrorDetail(
        code=_short(error.get("code")),
        type=_short(error.get("type")),
        inner_code=_short(inner.get("code")),
        categories=categories,
        message=error.get("message") if isinstance(error.get("message"), str) else None,
    )


def status_error(
    vendor: str, status_code: int, body: object, retry_after: float | None
) -> LLMProviderError:
    """Our error for an HTTP error reply: `ContentRefused` for a 400 that refused the content,
    else `LLMProviderError`, with the provider's code and a short reason in the message."""
    detail = read_error_body(body)
    message = f"{vendor} returned HTTP {status_code}: {detail.describe()}"
    error_class = ContentRefused if status_code == 400 and detail.refused else LLMProviderError
    return error_class(
        message,
        status_code=status_code,
        retry_after=retry_after,
        error_code=detail.code or detail.type,
    )


def is_refused_400(status_code: int, body: object) -> bool:
    """Whether an HTTP error reply is a 400 that refused the content (retried once)."""
    return status_code == 400 and read_error_body(body).refused


def _short(value: object) -> str | None:
    """A code as a short string, or None. Codes are identifiers; anything long is not one."""
    if isinstance(value, str | int) and not isinstance(value, bool):
        text = str(value).strip()
        return text[:64] or None
    return None


def _one_line(text: str) -> str:
    return " ".join(text.split())


def elapsed_ms(started: float) -> int:
    """Milliseconds since `started` (a `time.monotonic()` value)."""
    return round((time.monotonic() - started) * 1000)

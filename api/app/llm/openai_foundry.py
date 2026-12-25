"""GPT on Azure Foundry, through the OpenAI SDK (architecture §14).

Uses the OpenAI-compatible v1 endpoint (`https://<resource>.openai.azure.com/openai/v1`), where
`model` is the deployment name, and Chat Completions with structured outputs:
`response_format: {type: json_schema, json_schema: {name, schema, strict: true}}`.

Strict mode accepts only a subset of JSON Schema, so the schema goes through
`schema_adapter.to_strict` first, and the reply comes back through `from_strict` and is then
validated against the caller's original schema with jsonschema.

Auth is the Foundry API key, or Microsoft Entra ID: pass `token_provider` (a callable returning a
bearer token, e.g. `azure.identity.get_bearer_token_provider(...)`); it is called on every request.
"""

import base64
import json
import re
import time
from collections.abc import Callable, Sequence
from typing import Any, Final, Literal

import httpx2
import openai
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionContentPartParam,
    ChatCompletionMessageParam,
)
from openai.types.shared_params import ResponseFormatJSONSchema

from app.config import Settings, Stage, get_settings
from app.llm.base import (
    ChatMessage,
    ImageInput,
    JsonSchema,
    LLMConfigError,
    LLMProvider,
    LLMProviderError,
    LLMRefusalError,
    SchemaValidationError,
    Usage,
    check_request,
    elapsed_ms,
    validate_output,
)
from app.llm.retry import Retryable, RetryPolicy, call_with_retries, retry_after_seconds
from app.llm.schema_adapter import from_strict, to_strict

# Documents carry small print: always send images at full detail.
IMAGE_DETAIL: Final[Literal["high"]] = "high"


class GptFoundryProvider(LLMProvider):
    name = "gpt"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        token_provider: Callable[[], str] | None = None,
        http_client: httpx2.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings or get_settings()
        endpoint = self._settings.foundry_gpt_endpoint
        api_key = self._settings.foundry_gpt_api_key
        if endpoint is None:
            raise LLMConfigError("FOUNDRY_GPT_ENDPOINT is not set (see .env.example)")
        # Entra ID wins when given; the SDK then calls it for a fresh bearer token per request.
        credential: str | Callable[[], str]
        if token_provider is not None:
            credential = token_provider
        elif api_key is not None:
            credential = api_key.get_secret_value()
        else:
            raise LLMConfigError("FOUNDRY_GPT_API_KEY is not set (see .env.example)")
        self._client = openai.OpenAI(
            base_url=str(endpoint),
            api_key=credential,
            timeout=self._settings.llm_timeout_seconds,
            max_retries=0,  # call_with_retries is the only retry loop
            http_client=http_client,
        )
        self._policy = RetryPolicy(
            max_retries=self._settings.llm_max_retries,
            base_seconds=self._settings.llm_retry_base_seconds,
            max_seconds=self._settings.llm_retry_max_seconds,
        )
        self._sleep = sleep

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
        check_request(messages, schema, schema_name)
        strict_schema = to_strict(schema)
        model = model or self._settings.deployment("gpt", stage)
        response_format: ResponseFormatJSONSchema = {
            "type": "json_schema",
            "json_schema": {"name": schema_name, "schema": strict_schema, "strict": True},
        }
        api_messages = _to_api_messages(system, messages, images)

        def send() -> ChatCompletion:
            return self._client.chat.completions.create(
                model=model,
                messages=api_messages,
                response_format=response_format,
                max_completion_tokens=self._settings.llm_max_output_tokens,
            )

        started = time.monotonic()
        try:
            response, attempts = call_with_retries(
                send,
                policy=self._policy,
                classify=_classify,
                label=f"gpt {stage.value}",
                sleep=self._sleep,
            )
        except openai.APIStatusError as exc:
            reason = error_reason(exc.body)
            if exc.status_code == 400 and reason.startswith("content_filter"):
                # Azure's filter stopped the request itself: a refusal, like a filtered reply, so
                # the stage's fallback model may still read it.
                raise LLMRefusalError(
                    f"GPT's content filter refused the request ({reason})"
                ) from None
            raise LLMProviderError(
                f"GPT returned HTTP {exc.status_code} ({reason or type(exc).__name__})",
                status_code=exc.status_code,
                retry_after=retry_after_seconds(exc.response.headers),
            ) from None
        except openai.APIConnectionError as exc:
            raise LLMProviderError(f"Could not reach GPT ({type(exc).__name__})") from None

        usage = Usage(
            provider="gpt",
            model=model,
            input_tokens=response.usage.prompt_tokens if response.usage else 0,
            output_tokens=response.usage.completion_tokens if response.usage else 0,
            latency_ms=elapsed_ms(started),
            attempts=attempts,
        )
        try:
            return _read_output(response, schema, schema_name), usage
        except (SchemaValidationError, LLMRefusalError) as exc:
            exc.usage = usage  # the model answered: its tokens still count
            raise


_CODE = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def error_reason(body: object) -> str:
    """Why Azure refused a request, from its error codes only (never its message, which may
    quote the request): "context_length_exceeded", or "content_filter: jailbreak" naming the
    categories its filter flagged. Empty when the body names none."""
    if not isinstance(body, dict):
        return ""
    code = body.get("code")
    reason = code if isinstance(code, str) and _CODE.fullmatch(code) else ""
    inner = body.get("innererror")
    results = inner.get("content_filter_result") if isinstance(inner, dict) else None
    if isinstance(results, dict):
        flagged = sorted(
            name
            for name, result in results.items()
            if isinstance(result, dict) and result.get("filtered") and _CODE.fullmatch(name)
        )
        if flagged:
            reason = f"{reason or 'content_filter'}: {', '.join(flagged)}"
    return reason


def _to_api_messages(
    system: str, messages: Sequence[ChatMessage], images: Sequence[ImageInput]
) -> list[ChatCompletionMessageParam]:
    """System prompt first; images go into the last user message, before its text, each after
    its label when it has one."""
    result: list[ChatCompletionMessageParam] = [{"role": "system", "content": system}]
    for m in messages[:-1]:
        if m["role"] == "user":
            result.append({"role": "user", "content": m["content"]})
        else:
            result.append({"role": "assistant", "content": m["content"]})
    content: list[ChatCompletionContentPartParam] = []
    for image in images:
        if image.label:
            content.append({"type": "text", "text": image.label})
        content.append(
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:{image.media_type};base64,"
                    + base64.b64encode(image.data).decode("ascii"),
                    "detail": IMAGE_DETAIL,
                },
            }
        )
    content.append({"type": "text", "text": messages[-1]["content"]})
    result.append({"role": "user", "content": content})
    return result


def _read_output(response: ChatCompletion, schema: JsonSchema, schema_name: str) -> dict[str, Any]:
    if not response.choices:
        raise SchemaValidationError(f"{schema_name}: the reply has no choices")
    choice = response.choices[0]
    if choice.message.refusal is not None or choice.finish_reason == "content_filter":
        raise LLMRefusalError(f"GPT declined to answer ({schema_name})")
    if choice.finish_reason == "length":
        raise SchemaValidationError(f"{schema_name}: output cut off at the token limit")
    if not choice.message.content:
        raise SchemaValidationError(
            f"{schema_name}: no content in the reply (finish_reason={choice.finish_reason})"
        )
    try:
        data = json.loads(choice.message.content)
    except json.JSONDecodeError:
        # No `from exc`: its message quotes the document's text.
        raise SchemaValidationError(f"{schema_name}: output is not valid JSON") from None
    return validate_output(from_strict(data, schema), schema, schema_name)


def _classify(exc: Exception) -> Retryable | None:
    """Retry 429 and 5xx (honouring Retry-After) and dropped connections. A timeout is not
    retried: each attempt already waited the full LLM_TIMEOUT_SECONDS."""
    if isinstance(exc, openai.APIStatusError):
        if exc.status_code == 429 or exc.status_code >= 500:
            return Retryable(str(exc.status_code), retry_after_seconds(exc.response.headers))
        return None
    if isinstance(exc, openai.APITimeoutError):
        return None
    if isinstance(exc, openai.APIConnectionError):
        return Retryable("connection")
    return None

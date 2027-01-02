"""Claude on Azure Foundry, through the Anthropic SDK (architecture §14).

Structured output: the schema becomes the `input_schema` of a single tool named after it, and the
model is asked to call that tool. Forced tool use (`tool_choice` "tool"/"any") is not used: current
Claude models (Opus 5.5, Sonnet 5.5, Fable 5.x) reject it with a 400. `tool_choice` is "auto" with
parallel calls off, a reply without the tool call is a `SchemaValidationError`, and the tool input
is always checked with jsonschema.

Auth is the Foundry API key, or Microsoft Entra ID: pass `token_provider` (a callable returning a
bearer token, e.g. `azure.identity.get_bearer_token_provider(...)`); it is called on every request.
"""

import base64
import time
from collections.abc import Callable, Sequence
from typing import Any

import anthropic
import httpx2
from anthropic.types import (
    AssistantMessageParam,
    ImageBlockParam,
    Message,
    MessageParam,
    TextBlockParam,
    ToolParam,
    UserMessageParam,
)

from app.config import Settings, Stage, get_settings
from app.llm.base import (
    ChatMessage,
    ImageInput,
    JsonSchema,
    LLMConfigError,
    LLMProvider,
    LLMProviderError,
    LLMRefusalError,
    ProviderLimits,
    SchemaValidationError,
    Usage,
    check_limits,
    check_request,
    elapsed_ms,
    is_refused_400,
    status_error,
    validate_output,
)
from app.llm.retry import Retryable, RetryPolicy, call_with_retries, retry_after_seconds
from app.llm.schema_adapter import flatten

# What Claude accepts in one request (platform.claude.com/docs/en/build-with-claude/vision,
# checked 2026-12-26): 600 images, 8000 px a side, 10 MB an image base64-encoded. Past 20 images a
# stricter size applies; Foundry refused images over 2000 px then (S-34.23). The request cap is
# kept below the first-party 128 MB: Foundry doesn't publish its own.
LIMITS = ProviderLimits(
    max_images=600,
    max_image_px=8000,
    max_image_bytes=10 * 1024 * 1024,
    max_request_bytes=32 * 1024 * 1024,
    many_images=20,
    many_images_px=2000,
)

# The tool's description. Fixed protocol text, the same for every schema; stage prompts come in
# through `system` and are versioned files under schemas/.
TOOL_DESCRIPTION = "Record the result. Call this tool exactly once with the complete result."


class ClaudeFoundryProvider(LLMProvider):
    name = "claude"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        token_provider: Callable[[], str] | None = None,
        http_client: httpx2.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings or get_settings()
        endpoint = self._settings.foundry_claude_endpoint
        api_key = self._settings.foundry_claude_api_key
        if endpoint is None:
            raise LLMConfigError("FOUNDRY_CLAUDE_ENDPOINT is not set (see .env.example)")
        if api_key is None and token_provider is None:
            raise LLMConfigError("FOUNDRY_CLAUDE_API_KEY is not set (see .env.example)")
        self._client = anthropic.AnthropicFoundry(
            base_url=str(endpoint),
            # Entra ID wins when given; the key is then not sent.
            api_key=None if token_provider else api_key.get_secret_value() if api_key else None,
            azure_ad_token_provider=token_provider,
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
        check_limits("Claude", LIMITS, system, messages, images)
        model = model or self._settings.deployment("claude", stage)
        tool: ToolParam = {
            "name": schema_name,
            "description": TOOL_DESCRIPTION,
            # Layers merged: a top-level allOf is refused with HTTP 400. Answers are still checked
            # against `schema` itself.
            "input_schema": flatten(schema),
        }
        api_messages = _to_api_messages(messages, images)

        def send() -> Message:
            return self._client.messages.create(
                model=model,
                max_tokens=self._settings.llm_max_output_tokens,
                system=system,
                messages=api_messages,
                tools=[tool],
                tool_choice={"type": "auto", "disable_parallel_tool_use": True},
            )

        started = time.monotonic()
        try:
            response, attempts = call_with_retries(
                send,
                policy=self._policy,
                classify=_classify,
                label=f"claude {stage.value}",
                sleep=self._sleep,
            )
        except anthropic.APIStatusError as exc:
            raise status_error(
                "Claude", exc.status_code, exc.body, retry_after_seconds(exc.response.headers)
            ) from None
        except anthropic.APIConnectionError as exc:
            raise LLMProviderError(f"Could not reach Claude ({type(exc).__name__})") from None

        usage = Usage(
            provider="claude",
            model=model,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            latency_ms=elapsed_ms(started),
            attempts=attempts,
        )
        try:
            return _read_tool_input(response, schema, schema_name), usage
        except (SchemaValidationError, LLMRefusalError) as exc:
            exc.usage = usage  # the model answered: its tokens still count
            raise


def _to_api_messages(
    messages: Sequence[ChatMessage], images: Sequence[ImageInput]
) -> list[MessageParam]:
    """Text messages as they are; images go into the last user message, before its text, each
    after its label when it has one."""
    result: list[MessageParam] = []
    for m in messages[:-1]:
        if m["role"] == "user":
            result.append(UserMessageParam(role="user", content=m["content"]))
        else:
            result.append(AssistantMessageParam(role="assistant", content=m["content"]))
    content: list[ImageBlockParam | TextBlockParam] = []
    for image in images:
        if image.label:
            content.append({"type": "text", "text": image.label})
        content.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image.media_type,
                    "data": base64.b64encode(image.data).decode("ascii"),
                },
            }
        )
    content.append({"type": "text", "text": messages[-1]["content"]})
    result.append(UserMessageParam(role="user", content=content))
    return result


def _read_tool_input(response: Message, schema: JsonSchema, schema_name: str) -> dict[str, Any]:
    if response.stop_reason == "refusal":
        raise LLMRefusalError(f"Claude declined to answer ({schema_name})")
    if response.stop_reason == "max_tokens":
        # A tool call cut off here may still parse, with rows missing (S-36.12).
        raise SchemaValidationError(f"{schema_name}: output cut off at the token limit")
    calls = [b for b in response.content if b.type == "tool_use" and b.name == schema_name]
    if not calls:
        raise SchemaValidationError(
            f"{schema_name}: no tool call in the reply (stop_reason={response.stop_reason})"
        )
    return validate_output(calls[0].input, schema, schema_name)


def _classify(exc: Exception) -> Retryable | None:
    """Retry 429 and 5xx (honouring Retry-After) and dropped connections, and once a 400 that
    refused the content (S-34.23): it often goes through on another try. Any other 4xx is a request
    we built wrong and is not retried. A timeout is not retried: each attempt already waited the
    full LLM_TIMEOUT_SECONDS."""
    if isinstance(exc, anthropic.APIStatusError):
        if exc.status_code == 429 or exc.status_code >= 500:
            return Retryable(str(exc.status_code), retry_after_seconds(exc.response.headers))
        if is_refused_400(exc.status_code, exc.body):
            return Retryable("400 refused", max_retries=1)
        return None
    if isinstance(exc, anthropic.APITimeoutError):
        return None
    if isinstance(exc, anthropic.APIConnectionError):
        return Retryable("connection")
    return None

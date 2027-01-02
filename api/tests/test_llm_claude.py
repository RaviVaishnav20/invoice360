"""Claude on Foundry through a mocked HTTP transport: no real AI calls."""

import base64
import io
import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx2
import pytest
from PIL import Image
from pydantic import AnyHttpUrl, SecretStr

from app.config import Settings, Stage, get_settings
from app.llm import (
    ChatMessage,
    ImageInput,
    LLMConfigError,
    LLMProviderError,
    LLMRefusalError,
    RequestTooLarge,
    SchemaValidationError,
)
from app.llm.claude_foundry import ClaudeFoundryProvider
from app.llm.retry import RetryPolicy, backoff_seconds

API_KEY = "test-foundry-key"
ENDPOINT = "https://example-resource.services.ai.azure.com/anthropic"

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "merchant": {"type": "string"},
        "total": {"type": "number"},
        "currency": {"type": "string", "pattern": "^[A-Z]{3}$"},
    },
    "required": ["merchant", "total", "currency"],
    "additionalProperties": False,
}
GOOD = {"merchant": "Carrefour", "total": 42.5, "currency": "AED"}
MESSAGES: list[ChatMessage] = [{"role": "user", "content": "Read this receipt."}]
PNG = b"\x89PNG\r\n\x1a\nfake"

Handler = Callable[[httpx2.Request], httpx2.Response]


def _message(content: list[dict[str, Any]], stop_reason: str = "tool_use") -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-sonnet",
            "content": content,
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 1200, "output_tokens": 35},
        },
    )


def _tool_reply(data: object, name: str = "receipt") -> httpx2.Response:
    return _message([{"type": "tool_use", "id": "toolu_1", "name": name, "input": data}])


def _error(status: int, headers: dict[str, str] | None = None) -> httpx2.Response:
    body = {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}
    return httpx2.Response(status, json=body, headers=headers)


class Recorder:
    """A mock transport that replays responses in order and keeps every request."""

    def __init__(self, *responses: httpx2.Response) -> None:
        self.responses = list(responses)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.responses.pop(0)

    def body(self, index: int = 0) -> dict[str, Any]:
        result: dict[str, Any] = json.loads(self.requests[index].content)
        return result


@pytest.fixture
def settings() -> Iterator[Settings]:
    yield get_settings().model_copy(
        update={
            "foundry_claude_endpoint": AnyHttpUrl(ENDPOINT),
            "foundry_claude_api_key": SecretStr(API_KEY),
            "claude_deployment_mid": "claude-sonnet-test",
            "llm_extract_model_class": "mid",
            "llm_max_retries": 3,
        }
    )


def _provider(
    settings: Settings, handler: Handler, sleeps: list[float] | None = None, **kwargs: Any
) -> ClaudeFoundryProvider:
    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    record = sleeps if sleeps is not None else []
    return ClaudeFoundryProvider(settings, http_client=client, sleep=record.append, **kwargs)


def _call(provider: ClaudeFoundryProvider, images: list[ImageInput] | None = None) -> Any:
    return provider.complete_structured(
        stage=Stage.EXTRACT,
        system="You read receipts.",
        messages=MESSAGES,
        images=images or [],
        schema=SCHEMA,
        schema_name="receipt",
    )


def test_success_returns_data_and_usage(settings: Settings) -> None:
    mock = Recorder(_tool_reply(GOOD))
    image = ImageInput(data=PNG, media_type="image/png")

    data, usage = _call(_provider(settings, mock), [image])

    assert data == GOOD
    assert usage.provider == "claude"
    assert usage.model == "claude-sonnet-test"
    assert (usage.input_tokens, usage.output_tokens, usage.attempts) == (1200, 35, 1)
    assert usage.latency_ms >= 0

    request = mock.requests[0]
    assert str(request.url) == f"{ENDPOINT}/v1/messages"
    assert request.headers["api-key"] == API_KEY
    body = mock.body()
    assert body["model"] == "claude-sonnet-test"
    assert body["system"] == "You read receipts."
    assert body["tools"][0]["name"] == "receipt"
    assert body["tools"][0]["input_schema"] == SCHEMA
    assert body["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}
    image_block, text_block = body["messages"][-1]["content"]
    assert image_block["type"] == "image"
    assert image_block["source"]["media_type"] == "image/png"
    assert base64.b64decode(image_block["source"]["data"]) == PNG
    assert text_block == {"type": "text", "text": "Read this receipt."}


def test_labelled_images_each_follow_their_label(settings: Settings) -> None:
    mock = Recorder(_tool_reply(GOOD))
    images = [
        ImageInput(data=PNG, media_type="image/png", label="Part 1 of 2"),
        ImageInput(data=PNG, media_type="image/png", label="Part 2 of 2"),
    ]

    _call(_provider(settings, mock), images)

    blocks = mock.body()["messages"][-1]["content"]
    assert [b["type"] for b in blocks] == ["text", "image", "text", "image", "text"]
    assert blocks[0] == {"type": "text", "text": "Part 1 of 2"}
    assert blocks[2] == {"type": "text", "text": "Part 2 of 2"}
    assert blocks[4] == {"type": "text", "text": "Read this receipt."}


LAYERED: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "receipt",
    "type": "object",
    "allOf": [
        {
            "type": "object",
            "properties": {"merchant": {"type": "string"}},
            "required": ["merchant"],
        },
        {"type": "object", "properties": {"total": {"type": "number", "minimum": 0}}},
    ],
}


def test_layered_schemas_are_sent_merged_and_answers_checked_against_the_layers(
    settings: Settings,
) -> None:
    """Claude refuses `allOf` at the top of a tool's input_schema with HTTP 400 (S-7.3 bug)."""
    mock = Recorder(_tool_reply({"merchant": "Lulu", "total": 5}), _tool_reply({"total": -1}))
    provider = _provider(settings, mock)

    def call() -> Any:
        return provider.complete_structured(
            stage=Stage.EXTRACT,
            system="s",
            messages=MESSAGES,
            images=[],
            schema=LAYERED,
            schema_name="receipt",
        )

    assert call()[0] == {"merchant": "Lulu", "total": 5}
    sent = mock.body()["tools"][0]["input_schema"]
    assert not {"allOf", "anyOf", "oneOf", "$schema"} & sent.keys()
    assert sent["type"] == "object"
    assert sent["properties"] == {
        "merchant": {"type": "string"},
        "total": {"type": "number", "minimum": 0},
    }
    assert sent["required"] == ["merchant"]
    assert "allOf" in LAYERED  # the caller's schema is not changed
    with pytest.raises(SchemaValidationError):  # missing merchant, negative total
        call()


def test_entra_token_provider_is_sent_instead_of_key(settings: Settings) -> None:
    mock = Recorder(_tool_reply(GOOD))
    provider = _provider(settings, mock, token_provider=lambda: "entra-token")

    _call(provider)

    assert mock.requests[0].headers["authorization"] == "Bearer entra-token"
    assert "api-key" not in mock.requests[0].headers


@pytest.mark.parametrize(
    "data",
    [
        {"merchant": "Carrefour", "total": "forty-two", "currency": "AED"},  # wrong type
        {"merchant": "Carrefour", "currency": "AED"},  # missing field
        {**GOOD, "extra": 1},  # field not in the schema
        {**GOOD, "currency": "dirham"},  # pattern
    ],
)
def test_invalid_output_raises_schema_validation_error(
    settings: Settings, data: dict[str, Any]
) -> None:
    with pytest.raises(SchemaValidationError) as excinfo:
        _call(_provider(settings, Recorder(_tool_reply(data))))
    # The message names where it failed, never the document's values.
    assert "forty-two" not in str(excinfo.value)
    assert "dirham" not in str(excinfo.value)


def test_reply_without_tool_call_raises_schema_validation_error(settings: Settings) -> None:
    text_only = _message([{"type": "text", "text": '{"merchant": "x"'}], stop_reason="end_turn")
    with pytest.raises(SchemaValidationError, match="no tool call"):
        _call(_provider(settings, Recorder(text_only)))


def test_a_reply_cut_off_at_the_token_limit_raises(settings: Settings) -> None:
    """Even when the cut-off tool call still parses, rows may be missing: it isn't accepted."""
    cut = _message(
        [{"type": "tool_use", "id": "toolu_1", "name": "receipt", "input": GOOD}],
        stop_reason="max_tokens",
    )
    with pytest.raises(SchemaValidationError, match="cut off at the token limit"):
        _call(_provider(settings, Recorder(cut)))


def test_refusal_raises_refusal_error(settings: Settings) -> None:
    refusal = _message([], stop_reason="refusal")
    with pytest.raises(LLMRefusalError):
        _call(_provider(settings, Recorder(refusal)))


def test_429_then_success_retries_after_backoff(settings: Settings) -> None:
    mock = Recorder(_error(429, {"retry-after": "2"}), _tool_reply(GOOD))
    sleeps: list[float] = []

    data, usage = _call(_provider(settings, mock, sleeps))

    assert data == GOOD
    assert usage.attempts == 2
    assert len(mock.requests) == 2
    assert sleeps == [2.0]  # Retry-After honoured


def test_5xx_retries_until_exhausted(settings: Settings) -> None:
    mock = Recorder(*[_error(503) for _ in range(4)])
    sleeps: list[float] = []

    with pytest.raises(LLMProviderError) as excinfo:
        _call(_provider(settings, mock, sleeps))

    assert excinfo.value.status_code == 503
    assert len(mock.requests) == 4  # the first attempt + llm_max_retries (3)
    assert len(sleeps) == 3


def test_400_is_not_retried(settings: Settings) -> None:
    mock = Recorder(_error(400), _tool_reply(GOOD))
    with pytest.raises(LLMProviderError) as excinfo:
        _call(_provider(settings, mock))
    assert excinfo.value.status_code == 400
    assert len(mock.requests) == 1


def test_connection_error_is_retried(settings: Settings) -> None:
    calls = 0

    def flaky(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx2.ConnectError("connection reset", request=request)
        return _tool_reply(GOOD)

    data, usage = _call(_provider(settings, flaky))
    assert data == GOOD
    assert usage.attempts == 2


def test_backoff_grows_with_jitter_and_is_capped() -> None:
    policy = RetryPolicy(max_retries=5, base_seconds=1.0, max_seconds=5.0)
    for retry, ceiling in [(0, 1.0), (1, 2.0), (2, 4.0), (5, 5.0)]:
        delays = [backoff_seconds(policy, retry, None) for _ in range(50)]
        assert all(0 <= d <= ceiling for d in delays)
    assert backoff_seconds(policy, 0, 60.0) == 5.0  # Retry-After still capped


def test_missing_configuration_is_reported(settings: Settings) -> None:
    no_key = settings.model_copy(update={"foundry_claude_api_key": None})
    with pytest.raises(LLMConfigError, match="FOUNDRY_CLAUDE_API_KEY"):
        ClaudeFoundryProvider(no_key)
    no_endpoint = settings.model_copy(update={"foundry_claude_endpoint": None})
    with pytest.raises(LLMConfigError, match="FOUNDRY_CLAUDE_ENDPOINT"):
        ClaudeFoundryProvider(no_endpoint)


def test_bad_arguments_fail_before_any_request(settings: Settings) -> None:
    mock = Recorder()
    provider = _provider(settings, mock)
    with pytest.raises(LLMConfigError):
        provider.complete_structured(Stage.EXTRACT, "s", MESSAGES, [], SCHEMA, "bad name!")
    with pytest.raises(LLMConfigError):
        provider.complete_structured(Stage.EXTRACT, "s", MESSAGES, [], {"type": "string"}, "x")
    assert mock.requests == []


# --- S-34.23: what a 400 says, and the limits checked before sending ---


def _png(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("L", (width, height), 255).save(buffer, format="PNG")
    return buffer.getvalue()


def test_a_400_keeps_the_provider_type_and_message(settings: Settings) -> None:
    body = {
        "type": "error",
        "error": {
            "type": "invalid_request_error",
            "message": "messages.0.content.1.image.source.base64: image exceeds 5 MB maximum",
        },
    }
    mock = Recorder(httpx2.Response(400, json=body), _tool_reply(GOOD))

    with pytest.raises(LLMProviderError) as excinfo:
        _call(_provider(settings, mock))

    assert excinfo.value.error_code == "invalid_request_error"
    assert str(excinfo.value) == (
        "Claude returned HTTP 400: invalid_request_error: "
        "messages.0.content.1.image.source.base64: image exceeds 5 MB maximum"
    )
    assert len(mock.requests) == 1


def test_a_large_image_among_more_than_20_fails_before_any_request(settings: Settings) -> None:
    small = ImageInput(data=_png(100, 100), media_type="image/png")
    large = ImageInput(data=_png(2100, 10), media_type="image/png")
    mock = Recorder(_tool_reply(GOOD))

    with pytest.raises(RequestTooLarge) as excinfo:
        _call(_provider(settings, mock), [small] * 20 + [large])

    assert str(excinfo.value) == (
        "Claude: image 21 is 2100 px, the most it accepts is 2000 px in a request with more "
        "than 20 images; not sent"
    )
    assert excinfo.value.error_code == "request_too_large"
    assert mock.requests == []


def test_the_same_large_image_in_a_short_request_is_sent(settings: Settings) -> None:
    large = ImageInput(data=_png(2100, 10), media_type="image/png")
    mock = Recorder(_tool_reply(GOOD))

    data, _ = _call(_provider(settings, mock), [large] * 20)

    assert data == GOOD
    assert len(mock.requests) == 1

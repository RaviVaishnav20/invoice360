"""GPT on Foundry through a mocked HTTP transport: no real AI calls."""

import base64
import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx2
import pytest
from pydantic import AnyHttpUrl, SecretStr

from app.config import Settings, Stage, get_settings
from app.llm import (
    ChatMessage,
    ContentRefused,
    ImageInput,
    LLMConfigError,
    LLMProviderError,
    LLMRefusalError,
    RequestTooLarge,
    SchemaValidationError,
)
from app.llm.openai_foundry import GptFoundryProvider

API_KEY = "test-foundry-gpt-key"
ENDPOINT = "https://example-resource.openai.azure.com/openai/v1"

# An optional field, so the strict schema differs from this one.
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "merchant": {"type": "string", "minLength": 1},
        "total": {"type": "number"},
        "currency": {"type": "string", "pattern": "^[A-Z]{3}$"},
        "tip": {"type": "number"},
    },
    "required": ["merchant", "total", "currency"],
    "additionalProperties": False,
}
GOOD = {"merchant": "Carrefour", "total": 42.5, "currency": "AED"}
MESSAGES: list[ChatMessage] = [
    {"role": "user", "content": "First page."},
    {"role": "assistant", "content": "Noted."},
    {"role": "user", "content": "Read this receipt."},
]
PNG = b"\x89PNG\r\n\x1a\nfake"

Handler = Callable[[httpx2.Request], httpx2.Response]


def completion(
    content: str | None,
    *,
    finish_reason: str = "stop",
    refusal: str | None = None,
) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 0,
            "model": "gpt-test",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content, "refusal": refusal},
                    "finish_reason": finish_reason,
                    "logprobs": None,
                }
            ],
            "usage": {"prompt_tokens": 1500, "completion_tokens": 40, "total_tokens": 1540},
        },
    )


def json_reply(data: object) -> httpx2.Response:
    return completion(json.dumps(data))


def _error(status: int, headers: dict[str, str] | None = None) -> httpx2.Response:
    body = {"error": {"code": str(status), "message": "slow down"}}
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
            "foundry_gpt_endpoint": AnyHttpUrl(ENDPOINT),
            "foundry_gpt_api_key": SecretStr(API_KEY),
            "gpt_deployment_mid": "gpt-test",
            "llm_extract_model_class": "mid",
            "llm_max_retries": 3,
            "llm_max_output_tokens": 4000,
        }
    )


def _provider(
    settings: Settings, handler: Handler, sleeps: list[float] | None = None, **kwargs: Any
) -> GptFoundryProvider:
    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    record = sleeps if sleeps is not None else []
    return GptFoundryProvider(settings, http_client=client, sleep=record.append, **kwargs)


def _call(provider: GptFoundryProvider, images: list[ImageInput] | None = None) -> Any:
    return provider.complete_structured(
        stage=Stage.EXTRACT,
        system="You read receipts.",
        messages=MESSAGES,
        images=images or [],
        schema=SCHEMA,
        schema_name="receipt",
    )


def test_success_returns_data_and_usage(settings: Settings) -> None:
    mock = Recorder(json_reply({**GOOD, "tip": None}))
    image = ImageInput(data=PNG, media_type="image/png")

    data, usage = _call(_provider(settings, mock), [image])

    assert data == GOOD  # the strict-mode null for the missing tip is removed
    assert usage.provider == "gpt"
    assert usage.model == "gpt-test"
    assert (usage.input_tokens, usage.output_tokens, usage.attempts) == (1500, 40, 1)
    assert usage.latency_ms >= 0

    request = mock.requests[0]
    assert str(request.url) == f"{ENDPOINT}/chat/completions"
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    body = mock.body()
    assert body["model"] == "gpt-test"
    assert body["max_completion_tokens"] == 4000
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["name"] == "receipt"
    assert fmt["json_schema"]["strict"] is True
    sent = fmt["json_schema"]["schema"]
    assert sent["required"] == ["merchant", "total", "currency", "tip"]
    assert sent["properties"]["tip"] == {"type": ["number", "null"]}
    assert "minLength" not in sent["properties"]["merchant"]

    system, first, reply, last = body["messages"]
    assert system == {"role": "system", "content": "You read receipts."}
    assert first == {"role": "user", "content": "First page."}
    assert reply == {"role": "assistant", "content": "Noted."}
    image_part, text_part = last["content"]
    assert image_part["type"] == "image_url"
    prefix, encoded = image_part["image_url"]["url"].split(",", 1)
    assert prefix == "data:image/png;base64"
    assert base64.b64decode(encoded) == PNG
    assert image_part["image_url"]["detail"] == "high"
    assert text_part == {"type": "text", "text": "Read this receipt."}


def test_labelled_images_each_follow_their_label(settings: Settings) -> None:
    mock = Recorder(json_reply({**GOOD, "tip": None}))
    images = [
        ImageInput(data=PNG, media_type="image/png", label="Page 1 of 2"),
        ImageInput(data=PNG, media_type="image/png", label="Page 2 of 2"),
    ]

    _call(_provider(settings, mock), images)

    parts = mock.body()["messages"][-1]["content"]
    assert [p["type"] for p in parts] == ["text", "image_url", "text", "image_url", "text"]
    assert parts[0] == {"type": "text", "text": "Page 1 of 2"}
    assert parts[2] == {"type": "text", "text": "Page 2 of 2"}
    assert parts[4] == {"type": "text", "text": "Read this receipt."}


def test_optional_field_with_a_value_is_kept(settings: Settings) -> None:
    data, _ = _call(_provider(settings, Recorder(json_reply({**GOOD, "tip": 5.0}))))
    assert data == {**GOOD, "tip": 5.0}


def test_entra_token_provider_is_sent_instead_of_key(settings: Settings) -> None:
    mock = Recorder(json_reply(GOOD))
    _call(_provider(settings, mock, token_provider=lambda: "entra-token"))
    assert mock.requests[0].headers["authorization"] == "Bearer entra-token"


@pytest.mark.parametrize(
    "data",
    [
        {"merchant": "Carrefour", "total": "forty-two", "currency": "AED"},  # wrong type
        {"merchant": "Carrefour", "currency": "AED"},  # missing field
        {**GOOD, "currency": "dirham"},  # pattern
        {**GOOD, "merchant": ""},  # minLength: dropped from the strict schema, still enforced
        {**GOOD, "total": None},  # null in a required field
    ],
)
def test_invalid_output_raises_schema_validation_error(
    settings: Settings, data: dict[str, Any]
) -> None:
    with pytest.raises(SchemaValidationError) as excinfo:
        _call(_provider(settings, Recorder(json_reply(data))))
    assert "forty-two" not in str(excinfo.value)
    assert "dirham" not in str(excinfo.value)


def test_invalid_json_raises_schema_validation_error(settings: Settings) -> None:
    with pytest.raises(SchemaValidationError, match="not valid JSON") as excinfo:
        _call(_provider(settings, Recorder(completion('{"merchant": "Carrefour"'))))
    assert "Carrefour" not in str(excinfo.value)


def test_truncated_output_raises_schema_validation_error(settings: Settings) -> None:
    truncated = completion('{"merchant": "Carr', finish_reason="length")
    with pytest.raises(SchemaValidationError, match="token limit"):
        _call(_provider(settings, Recorder(truncated)))


@pytest.mark.parametrize(
    "response",
    [
        completion(None, refusal="I can't help with that."),
        completion(None, finish_reason="content_filter"),
    ],
)
def test_refusal_raises_refusal_error(settings: Settings, response: httpx2.Response) -> None:
    with pytest.raises(LLMRefusalError):
        _call(_provider(settings, Recorder(response)))


def test_429_then_success_retries_after_backoff(settings: Settings) -> None:
    mock = Recorder(_error(429, {"retry-after-ms": "1500"}), json_reply(GOOD))
    sleeps: list[float] = []

    data, usage = _call(_provider(settings, mock, sleeps))

    assert data == GOOD
    assert usage.attempts == 2
    assert len(mock.requests) == 2
    assert sleeps == [1.5]  # Retry-After honoured


def test_5xx_retries_until_exhausted(settings: Settings) -> None:
    mock = Recorder(*[_error(500) for _ in range(4)])
    sleeps: list[float] = []

    with pytest.raises(LLMProviderError) as excinfo:
        _call(_provider(settings, mock, sleeps))

    assert excinfo.value.status_code == 500
    assert len(mock.requests) == 4
    assert len(sleeps) == 3


@pytest.mark.parametrize("status", [400, 401, 404])
def test_client_errors_are_not_retried(settings: Settings, status: int) -> None:
    mock = Recorder(_error(status), json_reply(GOOD))
    with pytest.raises(LLMProviderError) as excinfo:
        _call(_provider(settings, mock))
    assert excinfo.value.status_code == status
    assert len(mock.requests) == 1


def test_connection_error_is_retried(settings: Settings) -> None:
    calls = 0

    def flaky(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx2.ConnectError("connection reset", request=request)
        return json_reply(GOOD)

    data, usage = _call(_provider(settings, flaky))
    assert data == GOOD
    assert usage.attempts == 2


def test_missing_configuration_is_reported(settings: Settings) -> None:
    no_key = settings.model_copy(update={"foundry_gpt_api_key": None})
    with pytest.raises(LLMConfigError, match="FOUNDRY_GPT_API_KEY"):
        GptFoundryProvider(no_key)
    no_endpoint = settings.model_copy(update={"foundry_gpt_endpoint": None})
    with pytest.raises(LLMConfigError, match="FOUNDRY_GPT_ENDPOINT"):
        GptFoundryProvider(no_endpoint)


def test_bad_arguments_fail_before_any_request(settings: Settings) -> None:
    mock = Recorder()
    provider = _provider(settings, mock)
    with pytest.raises(LLMConfigError):
        provider.complete_structured(Stage.EXTRACT, "s", MESSAGES, [], SCHEMA, "bad name!")
    open_object = {"type": "object", "properties": {"x": {"type": "object"}}}
    with pytest.raises(LLMConfigError, match="open object"):
        provider.complete_structured(Stage.EXTRACT, "s", MESSAGES, [], open_object, "x")
    assert mock.requests == []


# --- S-34.23: what a 400 says, a refused 400 retried once, the limits checked before sending ---

# What Azure sends back when its safety system flags a prompt, and when its content filter does.
INVALID_PROMPT = {
    "error": {
        "message": "Invalid prompt: your prompt was flagged as potentially violating our usage "
        "policy. Please try again with a different prompt.",
        "type": "invalid_request_error",
        "param": None,
        "code": "invalid_prompt",
    }
}
CONTENT_FILTER = {
    "error": {
        "message": "The response was filtered due to the prompt triggering Azure OpenAI's "
        "content management policy.",
        "type": None,
        "param": "prompt",
        "code": "content_filter",
        "status": 400,
        "innererror": {
            "code": "ResponsibleAIPolicyViolation",
            "content_filter_result": {
                "hate": {"filtered": False, "severity": "safe"},
                "self_harm": {"filtered": True, "severity": "medium"},
                "violence": {"filtered": False, "severity": "safe"},
            },
        },
    }
}


def _bad_request(body: dict[str, Any]) -> httpx2.Response:
    return httpx2.Response(400, json=body)


def test_a_400_invalid_prompt_is_retried_once_and_read(settings: Settings) -> None:
    mock = Recorder(_bad_request(INVALID_PROMPT), json_reply(GOOD))
    sleeps: list[float] = []

    data, usage = _call(_provider(settings, mock, sleeps))

    assert data == GOOD
    assert usage.attempts == 2
    assert len(sleeps) == 1


def test_a_400_refused_twice_is_content_refused_with_its_code(settings: Settings) -> None:
    mock = Recorder(*[_bad_request(INVALID_PROMPT) for _ in range(3)])

    with pytest.raises(ContentRefused) as excinfo:
        _call(_provider(settings, mock))

    assert len(mock.requests) == 2  # one retry only, though llm_max_retries is 3
    error = excinfo.value
    assert error.status_code == 400
    assert error.error_code == "invalid_prompt"
    assert str(error).startswith("GPT returned HTTP 400: invalid_prompt (invalid_request_error): ")
    assert "flagged as potentially violating" in str(error)


def test_a_content_filter_400_names_the_filtered_categories(settings: Settings) -> None:
    mock = Recorder(*[_bad_request(CONTENT_FILTER) for _ in range(2)])

    with pytest.raises(ContentRefused) as excinfo:
        _call(_provider(settings, mock))

    assert excinfo.value.error_code == "content_filter"
    assert "content_filter (ResponsibleAIPolicyViolation; filtered: self_harm)" in str(
        excinfo.value
    )


def test_another_400_is_not_retried_and_keeps_its_code(settings: Settings) -> None:
    body = {
        "error": {
            "message": "Invalid schema for response_format 'receipt'.",
            "type": "invalid_request_error",
            "param": "response_format",
            "code": "invalid_json_schema",
        }
    }
    mock = Recorder(_bad_request(body), json_reply(GOOD))

    with pytest.raises(LLMProviderError) as excinfo:
        _call(_provider(settings, mock))

    assert not isinstance(excinfo.value, ContentRefused)
    assert excinfo.value.error_code == "invalid_json_schema"
    assert "Invalid schema for response_format" in str(excinfo.value)
    assert len(mock.requests) == 1


def test_a_long_provider_message_is_cut_short(settings: Settings) -> None:
    body = {"error": {"code": "invalid_prompt", "message": "word " * 500}}
    mock = Recorder(*[_bad_request(body) for _ in range(2)])

    with pytest.raises(ContentRefused) as excinfo:
        _call(_provider(settings, mock))

    assert len(str(excinfo.value)) < 300


def test_too_many_images_fail_before_any_request(settings: Settings) -> None:
    mock = Recorder(json_reply(GOOD))
    images = [ImageInput(data=PNG, media_type="image/png") for _ in range(51)]

    with pytest.raises(RequestTooLarge, match="51 images, the most it accepts is 50"):
        _call(_provider(settings, mock), images)

    assert mock.requests == []

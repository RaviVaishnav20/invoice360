"""The same schema and request through both providers, with mocked transports: the pipeline can
switch provider without changing its call or its result."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import AnyHttpUrl, SecretStr

from app.config import Stage, get_settings
from app.llm import ChatMessage, ImageInput, LLMProvider
from app.llm.claude_foundry import ClaudeFoundryProvider
from app.llm.openai_foundry import GptFoundryProvider
from app.llm.schema_adapter import to_strict
from tests.test_llm_schema_adapter import INVOICE

COMPOSED = json.loads((Path(__file__).parent / "fixtures/composed_invoice_schema.json").read_text())

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "merchant": {"type": "string"},
        "total": {"type": "number"},
        "currency": {"type": "string", "pattern": "^[A-Z]{3}$"},
        "card_last4": {"type": "string", "pattern": "^[0-9]{4}$"},
    },
    "required": ["merchant", "total", "currency"],
    "additionalProperties": False,
}
RESULT = {"merchant": "Carrefour", "total": 42.5, "currency": "AED"}
MESSAGES: list[ChatMessage] = [{"role": "user", "content": "Read this receipt."}]
IMAGE = ImageInput(data=b"\x89PNG\r\n\x1a\nfake", media_type="image/png")


def _claude_reply(schema: dict[str, Any], data: dict[str, Any], name: str) -> httpx2.Response:
    """Claude fills the tool input with the original schema: optional fields left out."""
    return httpx2.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "m",
            "content": [{"type": "tool_use", "id": "t1", "name": name, "input": data}],
            "stop_reason": "tool_use",
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 5},
        },
    )


def _fill_nulls(data: Any, strict: dict[str, Any]) -> Any:
    """What GPT returns under the strict schema: every property present, null when absent."""
    if isinstance(data, dict):
        return {
            name: _fill_nulls(data[name], sub) if name in data else None
            for name, sub in strict["properties"].items()
        }
    if isinstance(data, list):
        return [_fill_nulls(item, strict["items"]) for item in data]
    return data


def _gpt_reply(schema: dict[str, Any], data: dict[str, Any], name: str) -> httpx2.Response:
    content = json.dumps(_fill_nulls(data, to_strict(schema)))
    return httpx2.Response(
        200,
        json={
            "id": "c1",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content, "refusal": None},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        },
    )


Reply = Callable[[dict[str, Any], dict[str, Any], str], httpx2.Response]


def _provider(kind: str, response: httpx2.Response) -> LLMProvider:
    settings = get_settings().model_copy(
        update={
            "foundry_claude_endpoint": AnyHttpUrl("https://r.services.ai.azure.com/anthropic"),
            "foundry_claude_api_key": SecretStr("k"),
            "foundry_gpt_endpoint": AnyHttpUrl("https://r.openai.azure.com/openai/v1"),
            "foundry_gpt_api_key": SecretStr("k"),
        }
    )
    client = httpx2.Client(transport=httpx2.MockTransport(lambda _: response))
    if kind == "claude":
        return ClaudeFoundryProvider(settings, http_client=client)
    return GptFoundryProvider(settings, http_client=client)


PROVIDERS = [("claude", _claude_reply), ("gpt", _gpt_reply)]


@pytest.mark.parametrize(("kind", "reply"), PROVIDERS)
@pytest.mark.parametrize(
    ("schema", "result", "name"),
    [(SCHEMA, RESULT, "receipt"), (COMPOSED, INVOICE, "invoice")],
    ids=["receipt", "composed_invoice"],
)
def test_same_schema_same_result_through_both_providers(
    kind: str, reply: Reply, schema: dict[str, Any], result: dict[str, Any], name: str
) -> None:
    provider = _provider(kind, reply(schema, result, name))

    data, usage = provider.complete_structured(
        Stage.EXTRACT, "You read receipts.", MESSAGES, [IMAGE], schema, name
    )

    assert data == result
    assert usage.provider == kind

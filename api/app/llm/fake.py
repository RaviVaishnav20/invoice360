"""The fake AI provider: recorded answers, never a real model (S-36.11, architecture §15).

Chosen for every stage by `LLM_FAKE=true`, which only the `make e2e` stack may set (locally and in
CI; `Settings` refuses it anywhere else). So the end-to-end tests upload real files through the
real pipeline, router and `llm_calls` log, with no Foundry keys and no cost.

Each call answers with `fake_responses/<schema_name>.json`, checked against the request's schema
the same way a real provider's output is (`validate_output`): an answer that no longer matches its
schema fails the call with `SchemaValidationError`, as a real model's would. A schema with no
recorded answer (the type generator's `type_draft`, for one) fails with `LLMConfigError`, which
the pipeline records like a missing key.

The recorded triage answer names no merchant (the invoice answer does): a merchant would collect
samples for a new invoice type (S-11.1), and the type generator, which has no recorded answer,
would fail and notify every admin.

Every upload would otherwise read as the same invoice, and the near-duplicate check (S-17.4)
would mark each one a copy of the last. So `{request}` in a recorded string is replaced by a short
hash of the request's text and images: the same file reads the same every time, another file gets
another invoice number.
"""

import hashlib
import json
import time
from collections.abc import Sequence
from functools import cache
from pathlib import Path
from typing import Any, ClassVar

from app.config import CallProvider, Stage
from app.llm.base import (
    ChatMessage,
    ImageInput,
    JsonSchema,
    LLMConfigError,
    LLMProvider,
    Usage,
    check_request,
    elapsed_ms,
    validate_output,
)

RESPONSES = Path(__file__).parent / "fake_responses"
PLACEHOLDER = "{request}"
# Each answer waits this long, as a model takes a few seconds, so the pipeline's stages are seen on
# the way (the e2e status chip test). Tests set it to 0.
LATENCY_SECONDS = 1.0


@cache
def recorded(schema_name: str) -> str:
    """A schema's recorded answer, as JSON text. Raises `LLMConfigError` when there is none."""
    path = RESPONSES / f"{schema_name}.json"
    if not path.is_file():
        raise LLMConfigError(f"the fake AI provider has no recorded answer for {schema_name}")
    return path.read_text("utf-8")


def request_hash(messages: Sequence[ChatMessage], images: Sequence[ImageInput]) -> str:
    """Eight hex digits from the request's messages and images (the system prompt is the same for
    every document of a stage, so it is left out)."""
    digest = hashlib.sha256()
    for message in messages:
        digest.update(message["content"].encode("utf-8"))
    for image in images:
        digest.update(image.data)
    return digest.hexdigest()[:8].upper()


def _fill(value: Any, request: str) -> Any:
    if isinstance(value, str):
        return value.replace(PLACEHOLDER, request)
    if isinstance(value, list):
        return [_fill(item, request) for item in value]
    if isinstance(value, dict):
        return {key: _fill(item, request) for key, item in value.items()}
    return value


class FakeProvider(LLMProvider):
    name: ClassVar[CallProvider] = "fake"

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
        started = time.monotonic()
        check_request(messages, schema, schema_name)
        time.sleep(LATENCY_SECONDS)
        answer = _fill(json.loads(recorded(schema_name)), request_hash(messages, images))
        data = validate_output(answer, schema, schema_name)
        usage = Usage("fake", model or "fake", 0, 0, elapsed_ms(started), 1)
        return data, usage

"""The fake AI provider of the e2e stack (S-36.11): recorded answers, checked against the request's
schema, chosen for every stage by LLM_FAKE, which only the e2e stack may set. No real AI calls."""

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app.config import Settings, SettingsError, Stage, get_settings
from app.llm import ChatMessage, ImageInput, LLMConfigError, SchemaValidationError
from app.llm.fake import RESPONSES, FakeProvider, recorded
from app.llm.router import CallContext, StageRouter, get_provider
from app.models import DocumentStatus, User
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import receipt, status_of, upload

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"items": {"type": "array"}},
    "required": ["items"],
    "additionalProperties": False,
}
MESSAGES: list[ChatMessage] = [{"role": "user", "content": "Read this receipt."}]


def _png(data: bytes) -> ImageInput:
    return ImageInput(data=data, media_type="image/png")


@pytest.fixture(autouse=True)
def no_latency(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.llm.fake.LATENCY_SECONDS", 0)


@pytest.fixture
def fake_ai(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The e2e stack's settings: E2E_STACK and LLM_FAKE on."""
    monkeypatch.setenv("E2E_STACK", "true")
    monkeypatch.setenv("LLM_FAKE", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


# --- The setting --------------------------------------------------------------------------------


def test_llm_fake_is_refused_outside_the_e2e_stack(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_FAKE", "true")
    monkeypatch.setenv("E2E_STACK", "false")
    get_settings.cache_clear()
    try:
        with pytest.raises(SettingsError, match="LLM_FAKE"):
            get_settings()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_llm_fake_is_off_by_default() -> None:
    assert get_settings().llm_fake is False


@pytest.mark.usefixtures("fake_ai")
def test_every_stage_goes_to_the_fake_with_no_fallback_or_override() -> None:
    for stage in Stage:
        router = get_provider(stage)
        assert router.primary == ("fake", "fake")
        assert router.fallback is None
    # An admin's "reprocess with…" never reaches a real model in the e2e stack either.
    assert get_provider(Stage.EXTRACT, override="gpt").primary == ("fake", "fake")


def test_real_providers_are_used_when_llm_fake_is_off(settings_with_fallback: Settings) -> None:
    router = StageRouter(Stage.EXTRACT, settings=settings_with_fallback)
    assert router.primary[0] == "claude"
    assert router.fallback is not None and router.fallback[0] == "gpt"


@pytest.fixture
def settings_with_fallback() -> Settings:
    return get_settings().model_copy(
        update={"llm_extract_provider": "claude", "llm_extract_fallback_provider": "gpt"}
    )


# --- Answers ------------------------------------------------------------------------------------


def test_answers_with_the_recorded_answer_for_the_schema() -> None:
    data, usage = FakeProvider().complete_structured(
        Stage.ITEM_CATEGORY, "system", MESSAGES, [], SCHEMA, "item_category"
    )
    assert data == {"items": []}
    assert (usage.provider, usage.input_tokens, usage.output_tokens) == ("fake", 0, 0)


def test_a_schema_with_no_recorded_answer_is_a_config_error() -> None:
    with pytest.raises(LLMConfigError, match="no recorded answer for type_draft"):
        FakeProvider().complete_structured(
            Stage.GENERATE_TYPE, "system", MESSAGES, [], SCHEMA, "type_draft"
        )


def test_an_answer_that_no_longer_fits_its_schema_fails_like_a_real_model() -> None:
    schema = {**SCHEMA, "required": ["items", "total"]}
    with pytest.raises(SchemaValidationError, match="item_category"):
        FakeProvider().complete_structured(
            Stage.ITEM_CATEGORY, "system", MESSAGES, [], schema, "item_category"
        )


def test_the_same_file_reads_the_same_and_another_file_gets_another_invoice_number() -> None:
    schema: dict[str, Any] = {"type": "object"}

    def invoice_no(image: bytes) -> str:
        data, _ = FakeProvider().complete_structured(
            Stage.EXTRACT, "system", MESSAGES, [_png(image)], schema, "invoice"
        )
        return str(data["invoice_no"])

    first = invoice_no(b"one")
    assert first == invoice_no(b"one")
    assert first != invoice_no(b"two")
    assert first.startswith("FAKE-") and "{request}" not in first


def test_every_recorded_answer_is_a_json_object() -> None:
    import json

    names = sorted(path.stem for path in RESPONSES.glob("*.json"))
    assert {"triage", "invoice", "item_category", "product_match", "merchant"} <= set(names)
    for name in names:
        assert isinstance(json.loads(recorded(name)), dict), name


# --- Through the router and the pipeline ---------------------------------------------------------


@pytest.mark.usefixtures("fake_ai")
def test_a_fake_call_is_logged_at_no_cost(db: Session, owner_engine: Engine) -> None:
    user = make_user(db)
    get_provider(Stage.ITEM_CATEGORY).complete_structured(
        "system", MESSAGES, [], SCHEMA, "item_category", context=CallContext(user_id=user.id)
    )
    with owner_engine.connect() as conn:
        row = conn.execute(
            text("SELECT provider, model, status, cost_usd FROM llm_calls WHERE user_id = :u"),
            {"u": user.id},
        ).one()
    assert (row.provider, row.model, row.status, row.cost_usd) == ("fake", "fake", "ok", 0)


@pytest.fixture
def real_routers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo the test fakes (conftest `eager_pipeline`) for the stages an invoice goes through, so
    the pipeline asks the real router, which sends each call to the fake provider. The
    near-duplicate check (S-17.4), off in other tests, is on as in the e2e stack."""
    from app.categorise import service as categorise
    from app.pipeline import extract, tasks, triage
    from app.products import service as products

    for module in (triage, extract, categorise, products):
        monkeypatch.setattr(module, "get_provider", get_provider)
    monkeypatch.setattr(tasks, "CHECK_DUPLICATES", True)


@pytest.mark.usefixtures("fake_ai", "real_routers")
def test_an_upload_is_read_by_the_fake_through_the_real_pipeline(
    db: Session, owner_engine: Engine
) -> None:
    user: User = make_user(db)
    with signed_in(user.email) as client:
        first = upload(client, receipt())
        second = upload(client, receipt(size=(1000, 1300)))
    assert status_of(user.id, first) == DocumentStatus.PROCESSED
    # Another file reads as another invoice, not a duplicate of the first (S-17.4).
    assert status_of(user.id, second) == DocumentStatus.PROCESSED
    with owner_engine.connect() as conn:
        calls = conn.execute(
            text("SELECT schema_name, provider, status FROM llm_calls WHERE user_id = :u"),
            {"u": user.id},
        ).all()
    assert {(c.schema_name, c.provider, c.status) for c in calls} >= {
        ("triage", "fake", "ok"),
        ("invoice", "fake", "ok"),
    }
    # Triage names no merchant, so no invoice type is proposed: the generator has no recorded
    # answer and would notify the admins when it gave up.
    with owner_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM type_proposals")).scalar() == 0

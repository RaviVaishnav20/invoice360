"""Generic extraction: the prompt, what is sent, the repair retry, and what is stored (S-7.2).

Answers come from recorded fixtures in `fixtures/extract/`; no test calls an AI service.
"""

import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session

from app.config import CallProvider, Settings, Stage, get_settings
from app.db import user_session
from app.extraction.models import InvoiceExtraction
from app.extraction.schema import compose_schema, load_base, load_category
from app.llm.base import (
    LLMProvider,
    LLMProviderError,
    SchemaValidationError,
    Usage,
    check_request,
    validate_output,
)
from app.llm.router import StageRouter
from app.llm.schema_adapter import flatten, to_strict
from app.models import (
    Document,
    DocumentEvent,
    DocumentPage,
    DocumentStatus,
    Invoice,
    InvoiceType,
    InvoiceTypeVersion,
    User,
)
from app.pipeline import extract, tasks
from app.pipeline.extract import (
    PAGE_TEXT_LIMIT,
    PROMPT_VERSION,
    TOTAL_TEXT_LIMIT,
    extract_document,
    load_prompt,
    plan_for,
)
from app.pipeline.pages import document_text
from app.pipeline.preprocess import DIGITAL
from app.registry.seed import seed_types
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    EXTRACT_FIXTURES,
    FULL_PATH,
    extract_fixture,
    fake_extract,
    fake_triage,
    path_of,
    receipt,
    status_of,
    triage_fixture,
    upload,
)
from tests.test_preprocess_pdf import digital_pdf

S = DocumentStatus
SCHEMAS = get_settings().schemas_path
# Each recorded answer and the triage category it was read under.
FIXTURES = {
    "amazon_ae": "ecommerce",
    "grocery_ae": "grocery",
    "grocery_long_ae": "grocery",
    "restaurant_ae": "restaurant",
    "emirates_eticket_ae": "travel",
    "emirates_family_eticket_ae": "travel",  # S-34.20: two passengers, two legs
    "flipkart_order_confirmation_in": "ecommerce",  # S-34.3: no line prices
    "irctc_train_ticket_in": "travel",  # S-34.35: a train ticket for two, two legs
    "redbus_bus_ticket_in": "travel",  # S-34.35: a bus ticket
    "uber_ride_ae": "travel",  # S-34.35: a cab ride
}


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def document_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        return db.scalars(select(Document).where(Document.id == document_id)).one()


def triage_for(
    category: str | None, country: str | None = "AE", currency: str | None = "AED"
) -> dict[str, Any]:
    """A triage answer for an invoice in `category` from `country`."""
    answer = triage_fixture("amazon_invoice")
    return {**answer, "category": category, "country": country, "currency": currency}


# --- The prompt files and recorded answers ---


def test_every_recorded_answer_matches_its_schema_and_model() -> None:
    assert sorted(p.stem for p in EXTRACT_FIXTURES.glob("*.json")) == sorted(FIXTURES)
    for name, category in FIXTURES.items():
        schema = compose_schema(load_base(SCHEMAS), load_category(SCHEMAS, category))
        data = extract_fixture(name)
        validate_output(data, schema, "invoice")
        model = InvoiceExtraction.model_validate(data)
        assert model.grand_total is not None and model.line_items


def test_every_composed_schema_is_sendable_to_both_providers() -> None:
    prompt = load_prompt(SCHEMAS)
    for category in (*FIXTURES.values(), "fuel", "pharmacy", "utility", "travel", None):
        plan = plan_for(SCHEMAS, prompt, triage_for(category))
        check_request([{"role": "user", "content": "x"}], plan.schema, "invoice")
        to_strict(plan.schema)
        # Claude's tool input_schema: no combinator at the top level (HTTP 400 otherwise).
        claude = flatten(plan.schema)
        assert claude["type"] == "object"
        assert not {"allOf", "anyOf", "oneOf"} & claude.keys(), category
        assert {"merchant", "grand_total", "line_items"} <= claude["properties"].keys()


def test_the_prompt_has_the_category_and_region_rules() -> None:
    prompt = load_prompt(SCHEMAS)
    plan = plan_for(SCHEMAS, prompt, triage_for("grocery", "AE"))
    assert (plan.category, plan.region) == ("grocery", "AE")
    assert "Document category: grocery: Supermarket and grocery receipts." in plan.system
    assert "Joined to the invoice base" not in plan.system
    assert "United Arab Emirates" in plan.system
    assert "{" not in plan.system  # every placeholder filled
    assert "never guess" in plan.system.lower()
    assert "card_last4" in plan.system and "payment_method" in plan.system


def test_india_gets_the_india_rules() -> None:
    plan = plan_for(SCHEMAS, load_prompt(SCHEMAS), triage_for("ecommerce", "IN", "INR"))
    assert plan.region == "IN"
    assert "India" in plan.system and "United Arab Emirates" not in plan.system


def test_the_region_comes_from_the_currency_when_the_country_is_unknown() -> None:
    plan = plan_for(SCHEMAS, load_prompt(SCHEMAS), triage_for("grocery", None, "INR"))
    assert plan.region == "IN"


def test_no_region_rules_for_another_country() -> None:
    prompt = load_prompt(SCHEMAS)
    for country, currency in (("GB", "GBP"), (None, None), ("GB", "AED")):
        plan = plan_for(SCHEMAS, prompt, triage_for("grocery", country, currency))
        assert plan.region is None
        assert prompt.no_region in plan.system
        assert "{" not in plan.system


@pytest.mark.parametrize("category", ["other", None])
def test_a_category_without_a_layer_uses_the_base_only(category: str | None) -> None:
    plan = plan_for(SCHEMAS, load_prompt(SCHEMAS), triage_for(category))
    assert plan.category is None
    assert len(plan.schema["allOf"]) == 1
    assert "Document category: general" in plan.system


def test_a_category_layer_is_joined_to_the_base() -> None:
    plan = plan_for(SCHEMAS, load_prompt(SCHEMAS), triage_for("restaurant"))
    assert len(plan.schema["allOf"]) == 2
    assert "covers" in json.dumps(plan.schema)


def test_a_subscription_reads_its_period_and_renewal_date() -> None:
    plan = plan_for(SCHEMAS, load_prompt(SCHEMAS), triage_for("subscription"))
    assert plan.category == "subscription"
    assert len(plan.schema["allOf"]) == 2
    assert {"service", "plan", "period", "renewal_date"} <= set(
        plan.schema["allOf"][1]["properties"]["category_fields"]["properties"]
    )
    assert "Document category: subscription" in plan.system


def test_extraction_text_caps_are_larger_than_triage() -> None:
    long = "x" * (PAGE_TEXT_LIMIT + 500)
    pages = [DocumentPage(page_no=n, text=long, pdf_kind=DIGITAL) for n in range(1, 8)]
    out = document_text(pages, "{pages}", page_limit=PAGE_TEXT_LIMIT, total_limit=TOTAL_TEXT_LIMIT)
    assert out is not None
    assert out.count("x") == TOTAL_TEXT_LIMIT
    assert f"x{'x' * PAGE_TEXT_LIMIT}" not in out  # no page over its cap


# --- Through the pipeline ---


def test_an_invoice_is_extracted_and_stored(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, triage_for("grocery"))
    router = fake_extract(monkeypatch, "grocery_ae")
    document_id = upload(asha_client, receipt())

    assert path_of(asha.id, document_id) == FULL_PATH
    [request] = router.requests
    assert request["schema_name"] == "invoice"
    assert request["context"].prompt_version == PROMPT_VERSION
    assert request["context"].document_id == document_id
    stored = document_of(asha.id, document_id).extraction
    assert stored == {
        "data": extract_fixture("grocery_ae"),
        "prompt_version": PROMPT_VERSION,
        "schema": {"base": 1, "category": "grocery", "category_version": 1, "region": "AE"},
        "repaired": False,
        "provisional": True,
        # The registry hasn't been seeded in this test: no type resolves.
        "type_key": None,
        "type_version_id": None,
        "resolved_by": None,
    }
    assert stored["data"]["payment_method"] == "card"
    assert stored["data"]["card_last4"] == "9876"


def test_an_unknown_store_records_the_generic_fallback_version(
    monkeypatch: pytest.MonkeyPatch, db: Session, asha: User, asha_client: TestClient
) -> None:
    seed_types(db, SCHEMAS)
    db.commit()
    expected = db.scalar(
        select(InvoiceTypeVersion.id)
        .join(InvoiceType, InvoiceType.id == InvoiceTypeVersion.type_id)
        .where(InvoiceType.key == "generic.ae.grocery", InvoiceTypeVersion.version == 4)
    )
    # A store with no type of its own (S-10.2 resolves Amazon to its own type).
    fake_triage(
        monkeypatch, {**triage_for("grocery"), "merchant_name": "Corner Grocery", "platform": None}
    )
    fake_extract(monkeypatch, "grocery_ae")
    document_id = upload(asha_client, receipt())

    assert path_of(asha.id, document_id) == FULL_PATH
    extraction = document_of(asha.id, document_id).extraction or {}
    assert extraction["type_version_id"] == str(expected)
    with user_session(asha.id) as user_db:
        invoice = user_db.scalars(select(Invoice).where(Invoice.document_id == document_id)).one()
    assert invoice.type_version_id == expected


def test_every_page_and_the_pdf_text_are_sent(
    monkeypatch: pytest.MonkeyPatch, asha_client: TestClient
) -> None:
    router = fake_extract(monkeypatch, "amazon_ae")
    files = [("files", ("bill.pdf", digital_pdf(), "application/pdf"))]
    assert asha_client.post("/documents", files=files).status_code == 201

    [request] = router.requests
    assert len(request["images"]) == 2
    content = request["messages"][-1]["content"]
    assert "2 image(s)" in content
    assert '<page number="1">' in content and '<page number="2">' in content
    assert "Order number 171-1234567-7654321" in content


def test_statements_and_non_bills_are_never_extracted(
    monkeypatch: pytest.MonkeyPatch, asha_client: TestClient
) -> None:
    router = fake_extract(monkeypatch)
    for fixture in ("menu", "bank_statement", "two_receipts"):
        fake_triage(monkeypatch, fixture)
        upload(asha_client, receipt())
    assert router.requests == []


# --- The repair retry ---


def test_a_schema_failure_is_repaired_once(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    error = SchemaValidationError("invoice: date fails 'pattern'; line_items/0 fails 'required'")
    router = fake_extract(monkeypatch, [error, extract_fixture("amazon_ae")])
    document_id = upload(asha_client, receipt())

    assert status_of(asha.id, document_id) == S.PROCESSED
    first, second = router.requests
    assert len(first["messages"]) == 1
    assert second["messages"][0] == first["messages"][0]
    repair = second["messages"][-1]
    assert repair["role"] == "user"
    assert "- date fails 'pattern'" in repair["content"]
    assert "- line_items/0 fails 'required'" in repair["content"]
    assert second["images"] == first["images"]
    assert second["schema"] == first["schema"]
    assert document_of(asha.id, document_id).extraction["repaired"] is True  # type: ignore[index]


def test_an_answer_the_model_rejects_is_repaired_without_quoting_values(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    bad = {**extract_fixture("amazon_ae"), "date": "2025-02-30"}  # matches the pattern only
    router = fake_extract(monkeypatch, [bad, extract_fixture("amazon_ae")])
    document_id = upload(asha_client, receipt())

    assert status_of(asha.id, document_id) == S.PROCESSED
    repair = router.requests[1]["messages"][-1]["content"]
    assert "- date fails 'date_from_datetime_parsing'" in repair
    assert "2025-02-30" not in repair
    stored = document_of(asha.id, document_id).extraction
    assert stored is not None and stored["data"]["date"] == "2025-04-03"


def test_a_tax_rate_over_100_is_repaired(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    good = extract_fixture("amazon_ae")
    bad = {**good, "line_items": [{**good["line_items"][0], "tax_rate": "250.00"}]}
    router = fake_extract(monkeypatch, [bad, extract_fixture("amazon_ae")])
    document_id = upload(asha_client, receipt())

    assert status_of(asha.id, document_id) == S.PROCESSED
    assert "line_items/0/tax_rate fails" in router.requests[1]["messages"][-1]["content"]


def test_a_second_failure_fails_the_document_and_stores_nothing(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    error = SchemaValidationError("invoice: grand_total fails 'pattern'")
    router = fake_extract(monkeypatch, [error, error])
    document_id = upload(asha_client, receipt())

    assert len(router.requests) == 2
    assert status_of(asha.id, document_id) == S.FAILED
    assert document_of(asha.id, document_id).extraction is None
    with user_session(asha.id) as db:
        details = db.scalars(
            select(DocumentEvent.details).where(
                DocumentEvent.document_id == document_id, DocumentEvent.to_status == "failed"
            )
        ).one()
    assert details == {"stage": "extract", "error": "SchemaValidationError"}


def test_a_provider_error_is_not_repaired(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    router = fake_extract(monkeypatch, LLMProviderError("HTTP 503", status_code=503))
    document_id = upload(asha_client, receipt())

    assert len(router.requests) == 1
    assert status_of(asha.id, document_id) == S.FAILED


# --- Running again, and the call log ---


def test_running_extraction_again_overwrites_and_adds_no_rows(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    router = fake_extract(monkeypatch, "amazon_ae")
    document_id = upload(asha_client, receipt())
    router.answers = [extract_fixture("restaurant_ae")]

    with user_session(asha.id) as db:
        rows_before = db.scalar(select(func.count()).select_from(DocumentEvent))
        document = db.get(Document, document_id)
        assert document is not None
        extract_document(db, document)
        db.commit()
        rows_after = db.scalar(select(func.count()).select_from(DocumentEvent))

    assert rows_after == rows_before
    stored = document_of(asha.id, document_id).extraction
    assert stored is not None and stored["data"]["merchant"] == "Example Grill"


class FixtureProvider(LLMProvider):
    name = "claude"

    def complete_structured(self, stage: Any, *args: Any, **kwargs: Any) -> Any:
        return extract_fixture("amazon_ae"), Usage("claude", kwargs["model"], 3000, 400, 40, 1)


def test_the_call_is_logged_in_llm_calls(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient, owner_engine: Engine
) -> None:
    settings: Settings = get_settings().model_copy(
        update={
            "claude_deployment_mid": "claude-sonnet-extract-t",
            "llm_extract_provider": "claude",
            "llm_extract_model_class": "mid",
            "llm_extract_fallback_provider": None,
        }
    )

    def providers(name: CallProvider) -> LLMProvider:
        return FixtureProvider()

    monkeypatch.setattr(
        extract,
        "get_provider",
        lambda stage, override=None: StageRouter(
            stage, settings=settings, providers=providers, override=override
        ),
    )
    document_id = upload(asha_client, receipt())

    assert status_of(asha.id, document_id) == S.PROCESSED
    with owner_engine.connect() as conn:
        rows = conn.execute(
            text("SELECT * FROM llm_calls WHERE document_id = :d AND stage = :s"),
            {"d": document_id, "s": Stage.EXTRACT.value},
        ).all()
    [row] = rows
    assert (row.model, row.prompt_version, row.schema_name, row.status) == (
        "claude-sonnet-extract-t",
        PROMPT_VERSION,
        "invoice",
        "ok",
    )
    assert "Wireless mouse" not in json.dumps([str(v) for v in row])  # never holds the answer


def test_tasks_run_the_real_extract_stage() -> None:
    assert "extract" in tasks.STAGE_WORK

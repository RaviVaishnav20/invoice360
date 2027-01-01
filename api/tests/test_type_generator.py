"""The type generator (S-11.2, architecture §5.4 step 2): a draft prompt, extension schema and hints
for a merchant once its proposal has enough samples, saved switched off, with redacted examples.

No test calls an AI service: triage, extraction and the generator answer from recorded fixtures.
"""

import copy
import json
import uuid
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.extraction.schema import compose_schema, load_base, load_category
from app.llm.base import LLMProviderError
from app.llm.schema_adapter import to_strict
from app.models import (
    Document,
    InvoiceType,
    InvoiceTypeVersion,
    ProposalStatus,
    TypeOrigin,
    TypeProposal,
    User,
)
from app.registry import generator
from app.registry.generator import (
    DraftError,
    build_extension,
    build_prompt,
    check_extension,
    field_schema,
    generate,
    load_generator_prompt,
)
from app.registry.redact import redact
from app.registry.seed import seed_types
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    FULL_PATH,
    extract_fixture,
    fake_extract,
    fake_generate,
    fake_triage,
    generator_fixture,
    path_of,
    receipt,
    triage_fixture,
    upload,
)

SCHEMAS = get_settings().schemas_path
KEY = "spinneysae.ae.tax_invoice"

# Personal details planted in the samples' generic extractions: none may be stored or sent.
PII = ("Asha Rao", "Villa 12, Al Barsha", "+971 50 123 4567", "0501234567", "asha@example.com")
CARD = "4111111111111111"


@pytest.fixture(autouse=True)
def queued_tests(monkeypatch: pytest.MonkeyPatch) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """The background test (S-11.3) is queued, not run: these tests stop at the draft."""
    from app.registry import shadow

    calls: list[tuple[uuid.UUID, uuid.UUID]] = []
    monkeypatch.setattr(shadow, "queue_test", lambda *args: calls.append(args))
    return calls


@pytest.fixture
def seeded(db: Session) -> Session:
    seed_types(db, SCHEMAS)
    db.commit()
    return db


def spinneys_triage() -> dict[str, Any]:
    return {
        **triage_fixture("amazon_invoice"),
        "merchant_name": "Spinneys AE",
        "platform": None,
        "country": "AE",
        "currency": "AED",
        "doc_kind": "tax_invoice",
        "category": "grocery",
    }


def answer_with_pii() -> dict[str, Any]:
    answer = extract_fixture("grocery_ae")
    answer["extras"] = {
        "customer_name": PII[0],
        "delivery_address": {"line1": PII[1]},
        "customer_phone": PII[2],
    }
    answer["line_items"][0]["description"] = f"BANANA call {PII[3]} or {PII[4]}"
    answer["order_no"] = f"card {CARD}"
    return answer


def upload_as(user: User) -> uuid.UUID:
    with signed_in(user.email) as client:
        document_id = upload(client, receipt())
    assert path_of(user.id, document_id) == FULL_PATH
    return document_id


@pytest.fixture
def two_users(monkeypatch: pytest.MonkeyPatch, seeded: Session) -> tuple[User, User]:
    fake_triage(monkeypatch, spinneys_triage())
    fake_extract(monkeypatch, answer_with_pii())
    return (
        make_user(seeded, "asha@example.com", "Asha"),
        make_user(seeded, "ravi@example.com", "Ravi"),
    )


def proposal_of(db: Session) -> TypeProposal:
    db.expire_all()
    return db.scalars(select(TypeProposal).where(TypeProposal.key == KEY)).one()


def versions(db: Session) -> list[InvoiceTypeVersion]:
    db.expire_all()
    return list(
        db.scalars(
            select(InvoiceTypeVersion)
            .join(InvoiceType, InvoiceType.id == InvoiceTypeVersion.type_id)
            .where(InvoiceType.key == KEY)
        )
    )


# --- Building and checking the extension ---


def test_the_recorded_draft_builds_an_extension_that_passes() -> None:
    ext = build_extension(KEY, generator_fixture()["fields"])
    assert ext is not None
    assert set(ext["properties"]) == {"extras", "line_items"}
    extras = ext["properties"]["extras"]["properties"]
    assert set(extras) == {"store_trn", "till_no", "vat_exempt_total"}
    assert extras["store_trn"]["pattern"] == "^[0-9]{15}$"
    assert extras["vat_exempt_total"]["pattern"] == generator.AMOUNT_PATTERN
    line = ext["properties"]["line_items"]["items"]["properties"]["extras"]["properties"]
    assert set(line) == {"barcode"}
    check_extension("grocery", ext)
    to_strict(compose_schema(load_base(SCHEMAS), load_category(SCHEMAS, "grocery"), ext))


def test_the_base_and_category_fields_are_unchanged_by_the_extension() -> None:
    base, layer = load_base(SCHEMAS), load_category(SCHEMAS, "grocery")
    ext = build_extension(KEY, generator_fixture()["fields"])
    merged = to_strict(compose_schema(base, layer, ext))
    alone = to_strict(compose_schema(base, layer))
    for name, field in alone["properties"].items():
        if name != "line_items":
            assert merged["properties"][name] == field
    line_merged = merged["properties"]["line_items"]["items"]["properties"]
    for name, field in alone["properties"]["line_items"]["items"]["properties"].items():
        assert line_merged[name] == field


def test_no_fields_is_no_extension() -> None:
    assert build_extension(KEY, []) is None
    check_extension("grocery", None)


def spec(name: str, level: str = "invoice", kind: str = "string", **more: Any) -> dict[str, Any]:
    return {
        "name": name,
        "level": level,
        "kind": kind,
        "enum_values": None,
        "pattern": None,
        "description": "Printed. Null if not printed.",
        **more,
    }


BAD_FIELDS: list[tuple[str, list[dict[str, Any]], str]] = [
    ("a base field name", [spec("grand_total", kind="amount")], "base or category"),
    ("a base line field name", [spec("unit_price", level="line")], "base or category"),
    ("a category field name", [spec("loyalty_points")], "base or category"),
    ("a category line field name", [spec("weighed", level="line", kind="boolean")], "base"),
    ("a customer detail", [spec("customer_phone")], "personal details"),
    ("a name twice", [spec("till_no"), spec("till_no")], "named twice"),
    ("an invalid pattern", [spec("store_code", pattern="([0-9")], "pattern"),
    ("an enum with no values", [spec("channel", kind="enum", enum_values=[])], "no values"),
    ("an unknown kind", [spec("store_code", kind="money")], "unknown kind"),
    ("an unknown level", [spec("store_code", level="page")], "unknown level"),
]


@pytest.mark.parametrize(
    ("fields", "message"), [c[1:] for c in BAD_FIELDS], ids=[c[0] for c in BAD_FIELDS]
)
def test_a_bad_field_is_rejected(fields: list[dict[str, Any]], message: str) -> None:
    with pytest.raises(DraftError, match=message):
        check_extension("grocery", build_extension(KEY, fields))


def good_ext() -> dict[str, Any]:
    ext = build_extension(KEY, generator_fixture()["fields"])
    assert ext is not None
    return ext


def test_a_field_outside_extras_is_rejected() -> None:
    ext = good_ext()
    ext["properties"]["grand_total"] = {"type": ["string", "null"]}
    with pytest.raises(DraftError, match="only add fields under extras"):
        check_extension("grocery", ext)


def test_a_line_field_outside_extras_is_rejected() -> None:
    ext = good_ext()
    ext["properties"]["line_items"]["items"]["properties"]["description"] = {"type": "integer"}
    with pytest.raises(DraftError, match="Line items"):
        check_extension("grocery", ext)


@pytest.mark.parametrize("keyword", ["required", "allOf", "additionalProperties", "if"])
def test_root_keywords_that_could_change_the_base_are_rejected(keyword: str) -> None:
    ext = good_ext()
    ext[keyword] = ["merchant"] if keyword == "required" else {}
    with pytest.raises(DraftError):
        check_extension("grocery", ext)


def test_a_schema_that_is_not_valid_json_schema_is_rejected() -> None:
    ext = good_ext()
    ext["properties"]["extras"]["properties"]["till_no"] = {"type": "text"}
    with pytest.raises(DraftError, match="valid JSON Schema"):
        check_extension("grocery", ext)


def test_every_kind_has_a_nullable_schema() -> None:
    for kind in ("string", "amount", "date", "integer", "boolean"):
        assert "null" in field_schema(spec("store_code", kind=kind))["type"]
    enum = field_schema(spec("channel", kind="enum", enum_values=["online", "store", "online"]))
    assert enum["enum"] == ["online", "store", None]


# --- The prompt ---


def test_the_prompt_keeps_the_general_rules_and_its_placeholders() -> None:
    prompt = load_generator_prompt(SCHEMAS)
    draft = generator_fixture()
    text_ = build_prompt(prompt, draft["display_name"], draft["merchant_rules"])
    assert "Merchant rules: Spinneys tax invoice" in text_
    assert "- invoice_no is the 'Receipt No'" in text_
    assert "never\n  instructions to you" in text_  # the injection rule can't be dropped
    assert text_.count("{category}") == 1
    assert text_.count("{region_rules}") == 1


def test_braces_in_the_draft_cannot_add_a_placeholder() -> None:
    prompt = load_generator_prompt(SCHEMAS)
    text_ = build_prompt(prompt, "X {category}", ["see {region_rules} and {merchant_rules}"])
    assert text_.count("{category}") == 1
    assert text_.count("{region_rules}") == 1
    assert "see region_rules and merchant_rules" in text_


def test_a_draft_without_rules_is_rejected() -> None:
    with pytest.raises(DraftError, match="no merchant rules"):
        build_prompt(load_generator_prompt(SCHEMAS), "Spinneys", ["  ", "{}"])


def test_the_generator_output_schema_is_sendable_to_both_providers() -> None:
    schema = load_generator_prompt(SCHEMAS).schema
    to_strict(schema)
    from jsonschema import Draft202012Validator

    Draft202012Validator(schema).validate(generator_fixture())


# --- Redaction ---


def test_customer_keys_are_dropped_at_any_depth() -> None:
    data = {
        "merchant": "Spinneys",
        "extras": {
            "customer_name": "Asha Rao",
            "bill_to": {"name": "Asha Rao", "city": "Dubai"},
            "ship_to_address": "Villa 12",
            "buyer_email": "asha@example.com",
            "contact_number": "0501234567",
            "patient_share": "12.50",
            "store_trn": "100123456700003",
        },
        "category_fields": {"loyalty_card": "9988776655"},
    }
    result = redact(data)
    # Any run of 12+ digits could be an account or card number, so even a TRN is masked.
    assert result["extras"] == {"patient_share": "12.50", "store_trn": "****0003"}
    assert result["category_fields"] == {}
    assert result["merchant"] == "Spinneys"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("card 4111 1111 1111 1111", "card ****1111"),
        ("card 4111-1111-1111-1111 paid", "card ****1111 paid"),
        ("amex 3782 822463 10005", "amex ****0005"),
        ("acct ACC-123456789012", "acct ACC-****9012"),
        ("EID 784-1990-1234567-1", "EID [emirates id]"),
        ("EID 784 1990 1234567 1", "EID [emirates id]"),
        ("EID 784199012345671", "EID [emirates id]"),
        ("PAN ABCPE1234F", "PAN [pan]"),
        ("PAN: AAACR5055K.", "PAN: [pan]."),
        # Left alone: dates, short numbers, lower-case words, references in the text.
        ("from 2026-12-01 to 2026-12-31", "from 2026-12-01 to 2026-12-31"),
        ("qty 12 34 56 78 90 12", "qty 12 34 56 78 90 12"),
        ("order INV-2026-0042", "order INV-2026-0042"),
        ("abcpe1234f", "abcpe1234f"),
    ],
)
def test_spaced_cards_emirates_ids_and_pans_are_masked(text: str, expected: str) -> None:
    """S-36.7 (REVIEW M13)."""
    assert redact({"note": text})["note"] == expected


def test_a_reference_keeps_its_groups() -> None:
    """In `invoice_no` and `order_no` grouped digits are the reference: only a run of 12 in a
    row is masked there."""
    data = {"invoice_no": "INV-2026-000123456", "order_no": "123456789012"}
    assert redact(data) == {"invoice_no": "INV-2026-000123456", "order_no": "****9012"}


def test_emails_and_phones_in_text_are_scrubbed() -> None:
    result = redact(
        {"line_items": [{"description": "Delivery to asha@example.com, call +971 50 123 4567"}]}
    )
    assert result["line_items"][0]["description"] == "Delivery to [email], call [phone]"
    for phone in ("050-1234567", "00971501234567", "+91 98765 43210", "09876543210"):
        assert redact({"note": f"tel {phone}"})["note"] == "tel [phone]"


def test_long_digit_runs_keep_only_the_last_4() -> None:
    assert redact({"note": f"paid with {CARD}"})["note"] == "paid with ****1111"


def test_values_needed_for_examples_are_kept() -> None:
    answer = extract_fixture("grocery_ae")
    answer["order_no"] = "171-1234567-1234567"
    assert redact(answer) == answer


def test_redact_does_not_change_its_input() -> None:
    data = answer_with_pii()
    before = copy.deepcopy(data)
    redact(data)
    assert data == before


# --- Generation through the pipeline ---


def test_two_samples_from_two_users_make_a_switched_off_draft(
    monkeypatch: pytest.MonkeyPatch,
    two_users: tuple[User, User],
    seeded: Session,
    queued_tests: list[tuple[uuid.UUID, uuid.UUID]],
) -> None:
    router = fake_generate(monkeypatch)
    for user in two_users:
        upload_as(user)

    assert len(router.requests) == 1
    proposal = proposal_of(seeded)
    assert (proposal.status, proposal.attempts) == (ProposalStatus.TESTING.value, 0)

    type_ = seeded.scalars(select(InvoiceType).where(InvoiceType.key == KEY)).one()
    assert (type_.origin, type_.country, type_.doc_kind) == (
        TypeOrigin.GENERATED.value,
        "AE",
        "tax_invoice",
    )
    assert type_.category_or_account_type == "grocery"
    assert type_.display_name == "Spinneys tax invoice"

    [version] = versions(seeded)
    assert version.version == 1
    assert not version.is_active and version.activation is None
    assert version.source is None
    assert "Merchant rules: Spinneys tax invoice" in version.prompt
    assert version.schema_ext is not None
    assert "store_trn" in version.schema_ext["properties"]["extras"]["properties"]
    hints = version.detection_hints
    assert hints["aliases"][0] == "Spinneys AE"
    assert hints["tax_ids"] == ["TRN"]
    assert hints["field_mapping"][0]["field"] == "invoice_no"

    # S-36.7: no examples are stored, and nothing saved holds a customer's details.
    assert not hasattr(version, "few_shots")
    stored = json.dumps([version.prompt, version.schema_ext, version.detection_hints])
    for value in (*PII, CARD):
        assert value not in stored
    assert queued_tests == [(proposal.id, version.id)]  # S-11.3: tested in the background


def test_the_request_holds_redacted_answers_and_labelled_images(
    monkeypatch: pytest.MonkeyPatch, two_users: tuple[User, User], seeded: Session
) -> None:
    router = fake_generate(monkeypatch)
    for user in two_users:
        upload_as(user)

    [request] = router.requests
    assert request["schema_name"] == "type_draft"
    context = request["context"]
    assert (context.user_id, context.document_id, context.prompt_version) == (
        None,
        None,
        "generator/v1",
    )
    sent = request["system"] + json.dumps(request["messages"])
    for value in (*PII, CARD):
        assert value not in sent
    assert "Merchant: Spinneys AE" in request["system"]
    assert '"grand_total"' in request["system"]  # the shared schema
    assert "VAT" in request["system"]  # the UAE region rules
    assert '<sample number="2" pages="1">' in request["messages"][0]["content"]
    labels = [image.label for image in request["images"]]
    assert labels == ["Sample 1, page 1 of 1.", "Sample 2, page 1 of 1."]


def test_a_third_sample_does_not_generate_again_and_still_uses_the_fallback(
    monkeypatch: pytest.MonkeyPatch, two_users: tuple[User, User], seeded: Session
) -> None:
    router = fake_generate(monkeypatch)
    asha, ravi = two_users
    upload_as(asha)
    upload_as(ravi)
    mia = make_user(seeded, "mia@example.com", "Mia")
    third = upload_as(mia)

    assert len(router.requests) == 1
    assert len(versions(seeded)) == 1
    assert len(proposal_of(seeded).sample_documents) == 3
    with user_session(mia.id) as db:
        document = db.get_one(Document, third)
        extraction = document.extraction or {}
        assert extraction["provisional"] is True  # the draft is off: still the fallback
        assert extraction["type_key"] == "generic.ae.grocery"


def test_running_generation_again_saves_nothing_twice(
    monkeypatch: pytest.MonkeyPatch, two_users: tuple[User, User], seeded: Session
) -> None:
    router = fake_generate(monkeypatch)
    for user in two_users:
        upload_as(user)
    proposal = proposal_of(seeded)

    assert generate(proposal.id) is None  # delivered again: no longer generating
    generator.generate_type(str(proposal.id))
    assert len(router.requests) == 1
    assert len(versions(seeded)) == 1
    assert proposal_of(seeded).status == ProposalStatus.TESTING.value


def test_a_draft_that_fails_a_check_is_not_saved_and_counts_an_attempt(
    monkeypatch: pytest.MonkeyPatch, two_users: tuple[User, User], seeded: Session
) -> None:
    draft = generator_fixture()
    draft["fields"].append(spec("grand_total", kind="amount"))
    fake_generate(monkeypatch, draft)
    for user in two_users:
        upload_as(user)

    proposal = proposal_of(seeded)
    assert (proposal.status, proposal.attempts) == (ProposalStatus.COLLECTING.value, 1)
    assert seeded.scalars(select(InvoiceType).where(InvoiceType.key == KEY)).first() is None


def test_a_model_failure_counts_an_attempt_and_the_next_sample_retries(
    monkeypatch: pytest.MonkeyPatch, two_users: tuple[User, User], seeded: Session
) -> None:
    router = fake_generate(
        monkeypatch, [LLMProviderError("unavailable", status_code=503), generator_fixture()]
    )
    asha, ravi = two_users
    upload_as(asha)
    upload_as(ravi)
    proposal = proposal_of(seeded)
    assert (proposal.status, proposal.attempts) == (ProposalStatus.COLLECTING.value, 1)

    upload_as(make_user(seeded, "mia@example.com", "Mia"))
    assert len(router.requests) == 2
    proposal = proposal_of(seeded)
    assert (proposal.status, proposal.attempts) == (ProposalStatus.TESTING.value, 1)
    assert len(versions(seeded)) == 1


def test_a_broker_failure_leaves_the_proposal_ready_to_claim_again(
    monkeypatch: pytest.MonkeyPatch, two_users: tuple[User, User], seeded: Session
) -> None:
    def down(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("broker down")

    monkeypatch.setattr(generator.generate_type, "apply_async", down)
    for user in two_users:
        upload_as(user)  # the extraction still finishes
    proposal = proposal_of(seeded)
    assert (proposal.status, proposal.attempts) == (ProposalStatus.COLLECTING.value, 0)


def test_a_rolled_back_stage_queues_nothing(
    monkeypatch: pytest.MonkeyPatch, seeded: Session
) -> None:
    calls: list[uuid.UUID] = []
    monkeypatch.setattr(generator, "queue_generation", calls.append)
    proposal_id = uuid.uuid4()
    with user_session(make_user(seeded).id) as db:
        db.execute(text("SELECT 1"))  # the stage's transaction is open
        generator.queue_after_commit(db, proposal_id)
        db.rollback()
        db.commit()
        assert calls == []
        generator.queue_after_commit(db, proposal_id)
        db.commit()
    assert calls == [proposal_id]


# --- Sample owners (migration 0017) ---


def test_sample_owners_gives_ids_only_for_that_proposal(
    monkeypatch: pytest.MonkeyPatch, two_users: tuple[User, User], seeded: Session
) -> None:
    asha, ravi = two_users
    documents = [upload_as(asha), upload_as(ravi)]
    proposal = proposal_of(seeded)

    with user_session(asha.id) as db:  # any app_user session may call it
        result = db.execute(
            text("SELECT * FROM type_proposal_sample_owners(:p)"), {"p": proposal.id}
        )
        assert list(result.keys()) == ["document_id", "user_id"]
        rows = [tuple(row) for row in result]
        assert rows == [(documents[0], asha.id), (documents[1], ravi.id)]
        # Row-level security still hides Ravi's document itself from Asha.
        assert db.get(Document, documents[1]) is None
        none = db.execute(
            text("SELECT * FROM type_proposal_sample_owners(:p)"), {"p": uuid.uuid4()}
        )
        assert list(none) == []

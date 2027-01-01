"""Background test and automatic switch-on of a generated type (S-11.3, architecture §5.4).

The gates are tested with crafted results; the whole flow runs through the eager pipeline, where
triage, extraction and the type generator answer from recorded fixtures. No test calls an AI
service.
"""

import json
import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.llm.base import LLMProviderError
from app.models import (
    Activation,
    AuditLog,
    Document,
    Invoice,
    InvoiceType,
    InvoiceTypeVersion,
    Notification,
    ProposalStatus,
    TypeProposal,
    User,
    UserRole,
)
from app.models.invoice import REVIEW_REVIEWED
from app.registry import shadow
from app.registry.admin import activate, system_session
from app.registry.generator import record_failure
from app.registry.proposals import count_failure
from app.registry.seed import seed_types
from app.registry.shadow import (
    BASE_FIELDS_CHANGED,
    NO_SAMPLES,
    SAMPLE_ERROR,
    VALIDATORS,
    GateOutcome,
    SampleResult,
    compare,
    evaluate_gates,
    explained,
)
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    FULL_PATH,
    events_of,
    extract_fixture,
    fake_extract,
    path_of,
    receipt,
    triage_fixture,
    upload,
)

SCHEMAS = get_settings().schemas_path
KEY = "spinneysae.ae.tax_invoice"
GENERIC = "generic.ae.grocery"

# --- The gates, with crafted results ---


def sample(**fields: Any) -> SampleResult:
    return SampleResult(document_id=uuid.uuid4(), **{"validation_passed": True, **fields})


def test_clean_samples_pass() -> None:
    outcome = evaluate_gates([sample(), sample(changed=["grand_total"])])
    assert (outcome.passed, outcome.reasons) == (True, [])


@pytest.mark.parametrize(
    ("results", "reasons"),
    [
        ([], [NO_SAMPLES]),
        ([sample(), sample(validation_passed=False)], [VALIDATORS]),
        ([sample(), SampleResult(uuid.uuid4(), error="LLMProviderError")], [SAMPLE_ERROR]),
        ([sample(changed=["invoice_no"], unexplained=["invoice_no"])], [BASE_FIELDS_CHANGED]),
        (
            [sample(validation_passed=False, unexplained=["date"])],
            [VALIDATORS, BASE_FIELDS_CHANGED],
        ),
    ],
)
def test_any_failing_sample_fails_the_draft(
    results: list[SampleResult], reasons: list[str]
) -> None:
    outcome = evaluate_gates(results)
    assert (outcome.passed, outcome.reasons) == (False, reasons)


def values(**changes: str | None) -> dict[str, str | None]:
    base: dict[str, str | None] = {
        "merchant_id": "m1",
        "invoice_no": "1042",
        "order_no": None,
        "date": "2025-04-03",
        "currency": "AED",
        "subtotal": "20",
        "tax_total": "1",
        "discount": None,
        "shipping": None,
        "grand_total": "21",
        "payment_method": "card",
        "card_last4": "9876",
        "line_items": "2|20",
    }
    return {**base, **changes}


def test_same_fields_change_nothing() -> None:
    assert compare(values(), values(), []) == ([], [])


def test_a_change_with_no_baseline_failure_is_unexplained() -> None:
    changed, unexplained = compare(values(), values(invoice_no="9999", grand_total="22"), [])
    assert changed == ["invoice_no", "grand_total"]
    assert unexplained == ["invoice_no", "grand_total"]


def test_a_change_that_fixes_a_baseline_failure_is_explained() -> None:
    draft = values(grand_total="22", tax_total="2", line_items="3|21", invoice_no="9")
    changed, unexplained = compare(values(), draft, ["grand_total"])
    assert changed == ["invoice_no", "tax_total", "grand_total", "line_items"]
    assert unexplained == ["invoice_no"]  # the totals hang together; the number doesn't


@pytest.mark.parametrize(
    ("name", "failures", "expected"),
    [
        ("date", ["date"], True),
        ("date", ["grand_total"], False),
        ("line_items", ["line_items/2"], True),
        ("subtotal", ["line_items"], True),
        ("currency", ["extras/type_fields/trn"], False),
        ("card_last4", [], False),
    ],
)
def test_explained(name: str, failures: list[str], expected: bool) -> None:
    assert explained(name, failures) is expected


# --- Through the pipeline ---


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


@pytest.fixture
def users(monkeypatch: pytest.MonkeyPatch, seeded: Session) -> tuple[User, User]:
    from tests.pipeline_helpers import fake_triage

    fake_triage(monkeypatch, spinneys_triage())
    return (
        make_user(seeded, "asha@example.com", "Asha"),
        make_user(seeded, "ravi@example.com", "Ravi"),
    )


def upload_as(user: User) -> uuid.UUID:
    with signed_in(user.email) as client:
        return upload(client, receipt())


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
            .order_by(InvoiceTypeVersion.version)
        )
    )


def read(user: User, document_id: uuid.UUID) -> tuple[dict[str, Any], Invoice]:
    with user_session(user.id) as db:
        document = db.get_one(Document, document_id)
        invoice = db.scalars(select(Invoice).where(Invoice.document_id == document_id)).one()
        db.expunge_all()
        return document.extraction or {}, invoice


def changed_number() -> dict[str, Any]:
    """An answer whose base fields pass every validator but whose invoice number differs."""
    answer = extract_fixture("grocery_ae")
    answer["invoice_no"] = "9999"
    return answer


REEXTRACTED = [*FULL_PATH, ("processed", "triage"), *FULL_PATH[4:]]


def test_a_good_draft_switches_on_and_the_samples_are_read_again(
    monkeypatch: pytest.MonkeyPatch, users: tuple[User, User], seeded: Session
) -> None:
    router = fake_extract(monkeypatch, "grocery_ae")
    documents = [upload_as(user) for user in users]

    proposal = proposal_of(seeded)
    assert (proposal.status, proposal.attempts) == (ProposalStatus.ACTIVE.value, 0)
    [version] = versions(seeded)
    assert version.is_active and version.activation == Activation.AUTO.value
    assert version.activated_at is not None

    results = version.shadow_results or {}
    assert (results["passed"], results["reasons"]) == (True, [])
    assert [s["document_id"] for s in results["samples"]] == [str(d) for d in documents]
    assert all(s["validation_passed"] and not s["changed"] for s in results["samples"])
    stored = json.dumps(results)
    for value in ("21.00", "1042", "9876", "BANANA", "Example Mart"):
        assert value not in stored  # field names only, never document content

    # 2 generic reads, 2 shadow reads with the draft, 2 re-extractions with it.
    prompt_versions = [r["context"].prompt_version for r in router.requests]
    draft = f"types/{KEY}/v1"
    assert prompt_versions[2:] == [draft] * 4
    shadow_owners = [r["context"].user_id for r in router.requests[2:4]]
    assert shadow_owners == [user.id for user in users]  # logged under each sample's owner

    for user, document_id in zip(users, documents, strict=True):
        extraction, invoice = read(user, document_id)
        assert (extraction["type_key"], extraction["provisional"]) == (KEY, False)
        assert invoice.provisional is False
        assert invoice.type_version_id == version.id
        assert path_of(user.id, document_id) == REEXTRACTED
        reextract = events_of(user.id, document_id)[len(FULL_PATH)]
        assert reextract.details == {"action": "reextract", "stage": "extract"}


def test_a_broken_draft_stays_off(
    monkeypatch: pytest.MonkeyPatch, users: tuple[User, User], seeded: Session
) -> None:
    good = extract_fixture("grocery_ae")
    fake_extract(monkeypatch, [good, good, changed_number()])  # the draft reads another number
    documents = [upload_as(user) for user in users]

    proposal = proposal_of(seeded)
    assert (proposal.status, proposal.attempts) == (ProposalStatus.COLLECTING.value, 1)
    [version] = versions(seeded)
    assert not version.is_active and version.activation is None
    results = version.shadow_results or {}
    assert (results["passed"], results["reasons"]) == (False, [BASE_FIELDS_CHANGED])
    assert results["samples"][0]["unexplained"] == ["invoice_no"]

    for user, document_id in zip(users, documents, strict=True):
        extraction, invoice = read(user, document_id)
        assert (extraction["type_key"], extraction["provisional"]) == (GENERIC, True)
        assert invoice.invoice_no == "1042"  # the test changed nothing the user sees
        assert path_of(user.id, document_id) == FULL_PATH


def test_a_sample_the_model_cannot_read_fails_the_draft(
    monkeypatch: pytest.MonkeyPatch, users: tuple[User, User], seeded: Session
) -> None:
    good = extract_fixture("grocery_ae")
    error = LLMProviderError("unavailable", status_code=503)
    fake_extract(monkeypatch, [good, good, error])
    for user in users:
        upload_as(user)

    assert proposal_of(seeded).status == ProposalStatus.COLLECTING.value
    [version] = versions(seeded)
    results = version.shadow_results or {}
    assert results["reasons"] == [SAMPLE_ERROR]
    assert results["samples"][0]["error"] == "LLMProviderError"


def test_after_a_failed_test_the_next_sample_drafts_and_tests_again(
    monkeypatch: pytest.MonkeyPatch, users: tuple[User, User], seeded: Session
) -> None:
    good = extract_fixture("grocery_ae")
    router = fake_extract(monkeypatch, [good, good, changed_number(), changed_number(), good])
    for user in users:
        upload_as(user)
    assert proposal_of(seeded).status == ProposalStatus.COLLECTING.value

    upload_as(make_user(seeded, "mia@example.com", "Mia"))  # read with `good` from here on
    proposal = proposal_of(seeded)
    assert (proposal.status, proposal.attempts) == (ProposalStatus.ACTIVE.value, 1)
    first, second = versions(seeded)
    assert not first.is_active and (first.shadow_results or {})["passed"] is False
    assert second.is_active and second.activation == Activation.AUTO.value
    assert len((second.shadow_results or {})["samples"]) == 3
    assert len(router.requests) == 3 + 2 + 3 + 3  # reads, test 1, test 2, re-extractions


@pytest.fixture
def drafted(
    monkeypatch: pytest.MonkeyPatch, users: tuple[User, User], seeded: Session
) -> tuple[uuid.UUID, uuid.UUID, list[uuid.UUID]]:
    """Two samples and a draft waiting for its test, which a test then runs itself."""
    monkeypatch.setattr(shadow, "queue_test", lambda *args: True)
    documents = [upload_as(user) for user in users]
    proposal = proposal_of(seeded)
    assert proposal.status == ProposalStatus.TESTING.value
    [version] = versions(seeded)
    return proposal.id, version.id, documents


def test_reviewed_or_corrected_invoices_are_not_read_again(
    users: tuple[User, User],
    seeded: Session,
    drafted: tuple[uuid.UUID, uuid.UUID, list[uuid.UUID]],
) -> None:
    asha, ravi = users
    proposal_id, version_id, (mine, theirs) = drafted
    with user_session(asha.id) as db:
        invoice = db.scalars(select(Invoice).where(Invoice.document_id == mine)).one()
        invoice.review_status = REVIEW_REVIEWED
        db.commit()

    outcome = shadow.run(proposal_id, version_id)
    assert outcome is not None and outcome.passed

    extraction, _ = read(asha, mine)
    assert extraction["type_key"] == GENERIC  # kept as the user reviewed it
    assert path_of(asha.id, mine) == FULL_PATH
    extraction, _ = read(ravi, theirs)
    assert extraction["type_key"] == KEY


def test_a_message_delivered_again_does_nothing(
    monkeypatch: pytest.MonkeyPatch,
    seeded: Session,
    drafted: tuple[uuid.UUID, uuid.UUID, list[uuid.UUID]],
) -> None:
    proposal_id, version_id, _ = drafted
    router = fake_extract(monkeypatch, "amazon_ae")  # the answer the samples were read with
    assert shadow.run(proposal_id, version_id) is not None
    calls = len(router.requests)

    assert shadow.run(proposal_id, version_id) is None
    shadow.run_background_test(str(proposal_id), str(version_id))
    assert len(router.requests) == calls
    proposal = proposal_of(seeded)
    assert (proposal.status, proposal.attempts) == (ProposalStatus.ACTIVE.value, 0)


def test_an_unexpected_error_counts_a_failed_test(
    monkeypatch: pytest.MonkeyPatch,
    seeded: Session,
    drafted: tuple[uuid.UUID, uuid.UUID, list[uuid.UUID]],
) -> None:
    proposal_id, version_id, _ = drafted

    def broken(*args: Any) -> None:
        raise RuntimeError("database gone")

    monkeypatch.setattr(shadow, "run_sample", broken)
    shadow.run_background_test(str(proposal_id), str(version_id))
    proposal = proposal_of(seeded)
    assert (proposal.status, proposal.attempts) == (ProposalStatus.COLLECTING.value, 1)
    assert not versions(seeded)[0].is_active


def test_a_broker_failure_sends_the_proposal_back_without_an_attempt(
    monkeypatch: pytest.MonkeyPatch, users: tuple[User, User], seeded: Session
) -> None:
    def down(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("broker down")

    monkeypatch.setattr(shadow.run_background_test, "apply_async", down)
    for user in users:
        upload_as(user)
    proposal = proposal_of(seeded)
    assert (proposal.status, proposal.attempts) == (ProposalStatus.COLLECTING.value, 0)


# --- Counting failures ---


def make_proposal(db: Session, status: ProposalStatus, attempts: int) -> uuid.UUID:
    proposal = TypeProposal(
        key=KEY,
        merchant="Spinneys AE",
        country="AE",
        doc_kind="tax_invoice",
        sample_documents=[],
        status=status.value,
        attempts=attempts,
    )
    db.add(proposal)
    db.commit()
    return proposal.id


def notifications_of(user: User) -> list[Notification]:
    with user_session(user.id) as db:
        found = list(db.scalars(select(Notification).where(Notification.user_id == user.id)))
        db.expunge_all()
        return found


@pytest.fixture
def people(db: Session) -> tuple[User, User]:
    return (
        make_user(db, "admin@example.com", "Admin", role=UserRole.ADMIN),
        make_user(db, "asha@example.com", "Asha"),
    )


def test_a_failed_test_goes_back_to_collecting(db: Session, people: tuple[User, User]) -> None:
    proposal_id = make_proposal(db, ProposalStatus.TESTING, 1)
    assert count_failure(proposal_id, ProposalStatus.TESTING) == ProposalStatus.COLLECTING
    proposal = proposal_of(db)
    assert (proposal.status, proposal.attempts) == (ProposalStatus.COLLECTING.value, 2)
    assert notifications_of(people[0]) == []


def test_the_third_failure_fails_the_proposal_and_notifies_admins(
    db: Session, people: tuple[User, User]
) -> None:
    admin, user = people
    proposal_id = make_proposal(db, ProposalStatus.TESTING, 2)
    assert count_failure(proposal_id, ProposalStatus.TESTING) == ProposalStatus.FAILED
    proposal = proposal_of(db)
    assert (proposal.status, proposal.attempts) == (ProposalStatus.FAILED.value, 3)

    [notice] = notifications_of(admin)
    assert notice.title == "New invoice type failed: Spinneys AE · UAE"
    assert notice.body == "Tried 3 times. Its invoices keep using the generic extractor."
    assert (notice.link, notice.type) == ("/invoice-types", "warning")
    assert notifications_of(user) == []  # admins only


def test_generator_failures_count_toward_the_limit(db: Session, people: tuple[User, User]) -> None:
    proposal_id = make_proposal(db, ProposalStatus.GENERATING, 2)
    record_failure(proposal_id)
    assert proposal_of(db).status == ProposalStatus.FAILED.value
    assert len(notifications_of(people[0])) == 1


def test_a_failure_is_counted_only_from_the_status_named(db: Session) -> None:
    proposal_id = make_proposal(db, ProposalStatus.ACTIVE, 0)
    assert count_failure(proposal_id, ProposalStatus.TESTING) is None
    proposal = proposal_of(db)
    assert (proposal.status, proposal.attempts) == (ProposalStatus.ACTIVE.value, 0)


def test_a_failed_proposal_is_not_generated_again(
    monkeypatch: pytest.MonkeyPatch, users: tuple[User, User], seeded: Session
) -> None:
    from app.registry import generator

    queued: list[uuid.UUID] = []
    monkeypatch.setattr(generator.generate_type, "apply_async", lambda **kw: queued.append(kw))
    proposal_id = make_proposal(seeded, ProposalStatus.FAILED, 3)
    for user in users:
        upload_as(user)
    proposal = proposal_of(seeded)
    assert proposal.id == proposal_id and proposal.status == ProposalStatus.FAILED.value
    assert len(proposal.sample_documents) == 2  # samples are still collected
    assert queued == []


# --- Switch-on notice and audit entry (S-11.4) ---


def draft_for(proposal_id: uuid.UUID) -> uuid.UUID:
    """A generated Spinneys type with v1 saved switched off, as the generator leaves it."""
    from app.models import TypeFamily, TypeOrigin
    from app.registry.admin import system_session

    with system_session() as db:
        type_ = InvoiceType(
            key=KEY,
            family=TypeFamily.INVOICE.value,
            display_name="Spinneys",
            merchant_or_bank="spinneysae",
            country="AE",
            category_or_account_type="grocery",
            doc_kind="tax_invoice",
            origin=TypeOrigin.GENERATED.value,
        )
        db.add(type_)
        db.flush()
        version = InvoiceTypeVersion(type_id=type_.id, version=1, prompt="Read it.", source=None)
        db.add(version)
        db.commit()
        return version.id


def test_a_switch_on_notifies_admins_and_is_audited(db: Session, people: tuple[User, User]) -> None:
    admin, user = people
    proposal_id = make_proposal(db, ProposalStatus.TESTING, 0)
    version_id = draft_for(proposal_id)
    saved = shadow.save_outcome(
        proposal_id, version_id, GateOutcome(True, []), [], [admin.id, user.id]
    )
    assert saved == ProposalStatus.ACTIVE

    [notice] = notifications_of(admin)
    assert notice.title == "New invoice type active: Spinneys AE · UAE (v1)"
    assert notice.body == "It passed its background test. Open it to roll it back."
    assert (notice.link, notice.type) == (f"/invoice-types/{KEY}", "info")
    assert notifications_of(user) == []

    db.expire_all()
    [entry] = db.scalars(select(AuditLog).where(AuditLog.action == "type.auto_activate")).all()
    assert entry.actor_id is None
    assert entry.details == {"key": KEY, "from_version": None, "to_version": 1}


def test_a_failed_test_sends_no_switch_on_notice(db: Session, people: tuple[User, User]) -> None:
    proposal_id = make_proposal(db, ProposalStatus.TESTING, 0)
    version_id = draft_for(proposal_id)
    saved = shadow.save_outcome(
        proposal_id, version_id, GateOutcome(False, [VALIDATORS]), [], [u.id for u in people]
    )
    assert saved == ProposalStatus.TESTING
    assert notifications_of(people[0]) == []


def test_one_users_samples_wait_for_an_admin(db: Session, people: tuple[User, User]) -> None:
    """S-36.7: a draft that passes with every sample from one user isn't switched on; the admin
    is asked, and switching it on from the type's page makes the proposal active."""
    admin, user = people
    proposal_id = make_proposal(db, ProposalStatus.TESTING, 0)
    version_id = draft_for(proposal_id)
    saved = shadow.save_outcome(
        proposal_id, version_id, GateOutcome(True, []), [], [user.id, user.id]
    )
    assert saved == ProposalStatus.APPROVAL

    db.expire_all()
    assert db.get_one(TypeProposal, proposal_id).status == ProposalStatus.APPROVAL.value
    assert not db.get_one(InvoiceTypeVersion, version_id).is_active
    assert db.scalars(select(AuditLog).where(AuditLog.action == "type.auto_activate")).all() == []
    [notice] = notifications_of(admin)
    assert notice.title == "Invoice type waiting for approval: Spinneys AE · UAE (v1)"
    assert notice.link == f"/invoice-types/{KEY}"
    assert notifications_of(user) == []

    with system_session() as system:
        activate(system, KEY, 1)
        system.commit()
    db.expire_all()
    assert db.get_one(TypeProposal, proposal_id).status == ProposalStatus.ACTIVE.value
    assert db.get_one(InvoiceTypeVersion, version_id).is_active

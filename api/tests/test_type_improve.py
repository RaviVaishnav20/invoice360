"""Improvements from corrections (S-11.5, architecture §5.4 step 7).

The scoring rules are tested with crafted values. The whole flow runs through the eager pipeline:
a generated Spinneys type switches on from two samples (S-11.3), more documents are read with it,
and users correct them on the detail page. Extraction answers by type version, and the generator
from its recorded fixture: no test calls an AI service.
"""

import json
import uuid
from collections import Counter
from collections.abc import Sequence
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.invoices.editing import HEADER_FIELDS, LINE_FIELDS
from app.llm.base import ChatMessage, ImageInput, JsonSchema, LLMProviderError, Usage
from app.llm.router import CallContext
from app.models import (
    Activation,
    AuditLog,
    Invoice,
    InvoiceType,
    InvoiceTypeVersion,
    Notification,
    User,
    UserRole,
)
from app.registry import improve
from app.registry.admin import get_type, system_session
from app.registry.improve import (
    SCORED,
    Score,
    build_note,
    field_name,
    is_better,
    merchant_rules,
    ready,
    score,
)
from app.registry.seed import seed_types
from app.registry.shadow import TrialRead
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    FakeRouter,
    extract_fixture,
    fake_generate,
    fake_triage,
    receipt,
    triage_fixture,
    upload,
)

SCHEMAS = get_settings().schemas_path
KEY = "spinneysae.ae.tax_invoice"
V1 = f"types/{KEY}/v1"
V2 = f"types/{KEY}/v2"
PRINTED = "1042"  # the invoice number every read returns, unless a test says otherwise
CORRECTED = "2042"  # what the users type in

# --- Scoring and the threshold ---


@pytest.mark.parametrize(("corrected", "expected"), [(0, False), (4, False), (5, True), (9, True)])
def test_the_threshold_is_five_corrected_documents(corrected: int, expected: bool) -> None:
    assert ready(corrected) is expected


def test_the_threshold_is_a_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TYPE_IMPROVE_MIN_CORRECTIONS", "2")
    get_settings.cache_clear()
    try:
        assert ready(2) is True
        assert ready(1) is False
    finally:
        monkeypatch.delenv("TYPE_IMPROVE_MIN_CORRECTIONS")
        get_settings.cache_clear()


def s(matched: int, validators: int = 5, documents: int = 5) -> Score:
    return Score(
        documents=documents,
        fields=len(SCORED) * documents,
        matched=matched,
        validators_passed=validators,
    )


@pytest.mark.parametrize(
    ("draft", "current", "better"),
    [
        (s(65), s(60), True),  # more fields right
        (s(60), s(60), False),  # a tie keeps the current version
        (s(55), s(60), False),  # worse
        (s(65, validators=4), s(60, validators=5), False),  # fails a validator the current passes
        (s(65, validators=5), s(60, validators=3), True),
        (s(26, documents=2), s(60), False),  # not the same documents
        (s(0, documents=0), s(0, documents=0), False),  # nothing to compare on
    ],
)
def test_only_a_better_draft_switches_on(draft: Score, current: Score, better: bool) -> None:
    assert is_better(draft, current) is better


def trial(**read: str | None) -> TrialRead:
    saved: dict[str, str | None] = dict.fromkeys(SCORED, "x")
    return TrialRead(saved=saved, saved_failures=[], read={**saved, **read}, validation_passed=True)


def test_score_counts_fields_right_and_errors() -> None:
    unread = TrialRead(saved=dict.fromkeys(SCORED, "x"), saved_failures=[], error="Boom")
    result = score([trial(), trial(invoice_no="y", grand_total="z"), unread])
    assert result.documents == 3
    assert result.fields == 3 * len(SCORED)
    assert result.matched == 2 * len(SCORED) - 2  # the unread document gets nothing right
    assert (result.validators_passed, result.errors) == (2, 1)


@pytest.mark.parametrize(
    ("path", "name"),
    [
        ("grand_total", "grand_total"),
        ("merchant", "merchant"),
        ("line_items/2/qty", "line_items[].qty"),
        ("line_items/3", "line_items"),
    ],
)
def test_correction_paths_become_field_names(path: str, name: str) -> None:
    assert field_name(path) == name


def test_the_note_names_the_current_rules_and_the_corrected_fields() -> None:
    prompt = "Rules...\n\nMerchant rules: Spinneys\n\n- Receipt No is invoice_no.\n\n{region_rules}"
    rules = merchant_rules(prompt)
    assert rules == "- Receipt No is invoice_no."
    note = build_note(1, rules, Counter({"invoice_no": 5, "line_items[].qty": 2}))
    assert "version 1" in note
    assert "- Receipt No is invoice_no." in note
    assert "- invoice_no: 5\n- line_items[].qty: 2" in note


# --- Through the pipeline ---


class ByVersion(FakeRouter):
    """Extraction that answers by the prompt version it is read with."""

    def __init__(self, answers: dict[str, dict[str, Any]], default: dict[str, Any]) -> None:
        super().__init__(default)
        self.by_version = answers
        self.default = default

    def complete_structured(
        self,
        system: str,
        messages: Sequence[ChatMessage],
        images: Sequence[ImageInput],
        schema: JsonSchema,
        schema_name: str,
        *,
        context: CallContext,
    ) -> tuple[dict[str, Any], Usage]:
        self.answers = [self.by_version.get(context.prompt_version or "", self.default)]
        return super().complete_structured(
            system, messages, images, schema, schema_name, context=context
        )


def numbered(number: str) -> dict[str, Any]:
    return {**extract_fixture("grocery_ae"), "invoice_no": number}


def read_by_version(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, dict[str, Any]] | None = None
) -> ByVersion:
    from app.pipeline import extract
    from app.registry import shadow

    router = ByVersion(answers or {}, numbered(PRINTED))
    monkeypatch.setattr(extract, "get_provider", lambda stage, override=None: router)
    monkeypatch.setattr(shadow, "get_provider", lambda stage, override=None: router)
    return router


@pytest.fixture
def seeded(db: Session) -> Session:
    seed_types(db, SCHEMAS)
    db.commit()
    return db


@pytest.fixture
def people(monkeypatch: pytest.MonkeyPatch, seeded: Session) -> tuple[User, User, User]:
    fake_triage(
        monkeypatch,
        {
            **triage_fixture("amazon_invoice"),
            "merchant_name": "Spinneys AE",
            "platform": None,
            "country": "AE",
            "currency": "AED",
            "doc_kind": "tax_invoice",
            "category": "grocery",
        },
    )
    return (
        make_user(seeded, "admin@example.com", "Admin", role=UserRole.ADMIN),
        make_user(seeded, "asha@example.com", "Asha"),
        make_user(seeded, "ravi@example.com", "Ravi"),
    )


Owned = list[tuple[User, uuid.UUID]]


def documents_of_v1(people: tuple[User, User, User], owners: list[User] | None = None) -> Owned:
    """Five documents read with Spinneys v1 (or one for each of `owners`): two samples, from
    two users, switch it on, the others follow."""
    _, asha, ravi = people
    owners = owners or [asha, ravi, asha, ravi, asha]
    documents = []
    for n, user in enumerate(owners):
        with signed_in(user.email) as client:  # a different photo each time: no duplicates
            documents.append((user, upload(client, receipt(size=(900 + n, 1200)))))
    return documents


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


def invoice_of(user: User, document_id: uuid.UUID) -> Invoice:
    with user_session(user.id) as db:
        invoice = db.scalars(select(Invoice).where(Invoice.document_id == document_id)).one()
        db.expunge(invoice)
        return invoice


def correct(user: User, document_id: uuid.UUID, number: str = CORRECTED) -> None:
    """Change the invoice number on the detail page, as the user would."""
    invoice_id = invoice_of(user, document_id).id
    with signed_in(user.email) as client:
        detail = client.get(f"/invoices/{invoice_id}").json()
        body = {key: detail[key] for key in ("merchant", *HEADER_FIELDS)}
        body["line_items"] = [
            {key: line[key] for key in ("id", *LINE_FIELDS)} for line in detail["line_items"]
        ]
        body["invoice_no"] = number
        response = client.put(f"/invoices/{invoice_id}", json=body)
        assert response.status_code == 200, response.text


def notices(db: Session, admin: User) -> list[tuple[str, str]]:
    db.expire_all()
    with user_session(admin.id) as session:
        rows = session.scalars(
            select(Notification)
            .where(Notification.user_id == admin.id)
            .order_by(Notification.created_at)
        )
        return [(n.type, n.title) for n in rows]


def spinneys(db: Session) -> InvoiceType:
    db.expire_all()
    return db.scalars(select(InvoiceType).where(InvoiceType.key == KEY)).one()


def test_after_five_corrections_a_better_version_switches_on(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    admin = people[0]
    reads = read_by_version(monkeypatch, {V2: numbered(CORRECTED)})  # v2 reads it right
    generated = fake_generate(monkeypatch)
    documents = documents_of_v1(people)
    [v1] = versions(seeded)
    assert v1.is_active
    assert all(invoice_of(u, d).type_version_id == v1.id for u, d in documents)

    for user, document_id in documents[:4]:
        correct(user, document_id)
    assert len(versions(seeded)) == 1  # four corrected documents are not enough
    assert len(generated.requests) == 1  # only the v1 draft

    calls = len(reads.requests)
    correct(*documents[4])
    v1, v2 = versions(seeded)
    assert v2.is_active and v2.activation == Activation.AUTO.value
    assert not v1.is_active

    # The draft came from the corrected documents, with the improvement note.
    request = generated.requests[-1]
    assert request["context"].prompt_version == "generator/improve/v1"
    assert request["context"].user_id is None
    assert "- invoice_no: 5" in request["messages"][0]["content"]
    assert CORRECTED in request["messages"][0]["content"]  # the corrected values as examples

    # Each corrected document was read with both versions, under its owner.
    compared = reads.requests[calls:]
    assert [r["context"].prompt_version for r in compared] == [V1, V2] * 5
    owners = {d: u.id for u, d in documents}
    assert all(r["context"].user_id == owners[r["context"].document_id] for r in compared)

    scores = v2.eval_scores or {}
    assert (scores["kind"], scores["against_version"], scores["better"]) == (
        "improvement",
        1,
        True,
    )
    assert scores["current"]["matched"] == 5 * len(SCORED) - 5
    assert scores["draft"]["matched"] == 5 * len(SCORED)
    assert all(d["current_wrong"] == ["invoice_no"] for d in scores["documents"])
    assert all(d["draft_wrong"] == [] for d in scores["documents"])
    without_ids = json.dumps({k: v for k, v in scores.items() if k != "documents"})
    for value in (CORRECTED, PRINTED, "Example Mart", "BANANA", "9876"):
        assert value not in without_ids  # counts and field names, never values

    # Nothing the users see changed: their corrections stay, and no document is read again.
    assert all(invoice_of(u, d).invoice_no == CORRECTED for u, d in documents)

    type_ = spinneys(seeded)
    assert type_.improving_at is None and type_.corrections_seen_at is not None
    audit = seeded.scalars(select(AuditLog).order_by(AuditLog.at.desc())).first()
    assert audit is not None and audit.actor_id is None
    assert audit.details == {
        "key": KEY,
        "from_version": 1,
        "to_version": 2,
        "reason": "improvement",
    }
    assert notices(seeded, admin)[-1] == (
        "info",
        "Invoice type improved: Spinneys tax invoice · UAE (v2)",
    )


def test_a_draft_that_is_not_better_stays_a_draft(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    admin = people[0]
    read_by_version(monkeypatch)  # v2 reads the same number as v1: a tie
    documents = documents_of_v1(people)
    for user, document_id in documents:
        correct(user, document_id)

    v1, v2 = versions(seeded)
    assert v1.is_active and v1.activation == Activation.AUTO.value
    assert not v2.is_active and v2.activation is None
    scores = v2.eval_scores or {}
    assert scores["better"] is False
    assert scores["draft"]["matched"] == scores["current"]["matched"]
    kind, title = notices(seeded, admin)[-1]
    assert kind == "warning"
    assert title == "Invoice type improvement kept as a draft: Spinneys tax invoice · UAE (v2)"
    assert spinneys(seeded).improving_at is None


def test_one_users_corrections_wait_for_an_admin(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    """S-36.7: a better draft made only from one user's corrections stays a draft, and the
    admins are asked to check it."""
    admin, asha, ravi = people
    read_by_version(monkeypatch, {V2: numbered(CORRECTED)})  # v2 reads it right
    fake_generate(monkeypatch)
    documents = documents_of_v1(people, [asha, ravi, asha, asha, asha, asha])
    for user, document_id in documents:
        if user.id == asha.id:
            correct(user, document_id)

    v1, v2 = versions(seeded)
    assert v1.is_active
    assert not v2.is_active and v2.activation is None
    assert (v2.eval_scores or {})["better"] is True
    assert notices(seeded, admin)[-1] == (
        "info",
        "Invoice type improvement waiting for approval: Spinneys tax invoice · UAE (v2)",
    )
    assert spinneys(seeded).improving_at is None


def test_corrections_are_used_once(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    read_by_version(monkeypatch)
    generated = fake_generate(monkeypatch)
    documents = documents_of_v1(people)
    for user, document_id in documents:
        correct(user, document_id)
    assert len(versions(seeded)) == 2
    drafts = len(generated.requests)

    correct(*documents[0], number="3042")  # one more corrected document is not five
    correct(*documents[1], number="3042")
    assert len(versions(seeded)) == 2
    assert len(generated.requests) == drafts


def test_a_failed_draft_releases_the_type_and_tells_the_admins(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    admin = people[0]
    read_by_version(monkeypatch)
    documents = documents_of_v1(people)
    fake_generate(monkeypatch, LLMProviderError("unavailable", status_code=503))
    for user, document_id in documents:
        correct(user, document_id)

    [v1] = versions(seeded)
    assert v1.is_active
    type_ = spinneys(seeded)
    assert type_.improving_at is None and type_.corrections_seen_at is not None
    assert notices(seeded, admin)[-1] == (
        "warning",
        "Invoice type improvement failed: Spinneys tax invoice · UAE",
    )


def test_a_type_already_being_improved_is_not_claimed_again(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    read_by_version(monkeypatch)
    queued: list[int] = []
    monkeypatch.setattr(improve.improve_type, "apply_async", lambda args, queue: queued.append(1))
    documents = documents_of_v1(people)
    for user, document_id in documents:
        correct(user, document_id)
    assert len(queued) == 1  # the fifth edit claimed it
    [v1] = versions(seeded)

    correct(*documents[0], number="3042")
    with system_session() as db:
        type_ = get_type(db, KEY)
        type_.corrections_seen_at = None  # count every corrected document again
        db.commit()
    assert improve.check(v1.id) is False  # still claimed by the first run
    assert len(queued) == 1


def test_seeded_types_are_not_improved(people: tuple[User, User, User], seeded: Session) -> None:
    with system_session() as db:
        amazon = get_type(db, "amazon.ae.tax_invoice")
        active = db.scalars(
            select(InvoiceTypeVersion).where(
                InvoiceTypeVersion.type_id == amazon.id, InvoiceTypeVersion.is_active
            )
        ).one()
    assert improve.check(active.id) is False

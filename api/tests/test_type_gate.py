"""Evaluation regression gate (S-33.1).

The scoring rules are tested with crafted reads. The whole flow runs through the eager pipeline: a
generated Spinneys type switches on from two samples (S-11.3), more documents are read with it,
users correct some of them, and the admin saves v2 and asks to switch it on. Extraction answers by
type version: no test calls an AI service.
"""

import json
import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.models import (
    Activation,
    AuditLog,
    GateStatus,
    InvoiceType,
    TypeVersionGate,
    User,
    UserRole,
)
from app.registry import gate, shadow
from app.registry.admin import activate, system_session
from app.registry.gate import Check, Metrics, judge, measure
from app.registry.seed import seed_types
from app.registry.shadow import BASE_FIELDS, LINES, TrialRead
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import fake_triage, triage_fixture
from tests.test_type_improve import (
    CORRECTED,
    KEY,
    SCHEMAS,
    V1,
    V2,
    correct,
    documents_of_v1,
    notices,
    numbered,
    read_by_version,
    versions,
)

BASE = f"/admin/types/{KEY}"
SCORED = (*BASE_FIELDS, LINES)

# --- Scoring (pure) ---


def trial(wrong: tuple[str, ...] = (), passed: bool = True) -> TrialRead:
    saved: dict[str, str | None] = dict.fromkeys(SCORED, "x")
    read = {**saved, **dict.fromkeys(wrong, "y")}
    return TrialRead(saved=saved, saved_failures=[], read=read, validation_passed=passed)


def test_measure_scores_fields_lines_and_validators() -> None:
    unread = TrialRead(saved=dict.fromkeys(SCORED, "x"), saved_failures=[], error="Boom")
    result = measure(
        [trial(), trial(("invoice_no", LINES), passed=False), trial(("grand_total",)), unread]
    )
    header = len(BASE_FIELDS)
    assert result.documents == 4
    assert result.field_accuracy == (4 * header - 2 - header) / (4 * header)
    assert result.line_items == 2 / 4  # the second read and the unread one got the lines wrong
    assert result.validators == 2 / 4
    assert result.errors == 1
    assert result.wrong["invoice_no"] == 2 and result.wrong[LINES] == 2
    assert measure([]) == Metrics()


def m(fields: float = 1.0, lines: float = 1.0, validators: float = 1.0) -> Metrics:
    return Metrics(documents=5, field_accuracy=fields, line_items=lines, validators=validators)


@pytest.mark.parametrize(
    ("candidate", "failing"),
    [
        (m(), []),
        (m(fields=0.98), []),  # a drop of exactly the tolerance passes
        (m(fields=0.979), ["field_accuracy"]),
        (m(lines=0.8, validators=0.6), ["line_items", "validators"]),
    ],
)
def test_a_metric_fails_when_it_drops_more_than_the_tolerance(
    candidate: Metrics, failing: list[str]
) -> None:
    checks = judge(m(), candidate, 0.02)
    assert [c.name for c in checks if c.failed] == failing


def test_a_better_candidate_passes_and_no_baseline_never_fails() -> None:
    assert not any(c.failed for c in judge(m(fields=0.5), m(fields=0.9), 0.0))
    assert judge(None, m(fields=0.1), 0.0)[0] == Check("field_accuracy", None, 0.1, None, False)


# --- Through the pipeline ---


@pytest.fixture
def seeded(db: Session) -> Session:
    seed_types(db, SCHEMAS)
    db.commit()
    return db


@pytest.fixture
def people(monkeypatch: pytest.MonkeyPatch, seeded: Session) -> tuple[User, User, User]:
    """The admin and two users; every upload triages as a Spinneys UAE tax invoice."""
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


def gates_of(db: Session) -> list[TypeVersionGate]:
    db.expire_all()
    return list(db.scalars(select(TypeVersionGate).order_by(TypeVersionGate.created_at)))


def audit(db: Session, action: str) -> list[AuditLog]:
    db.expire_all()
    return list(db.scalars(select(AuditLog).where(AuditLog.action == action)))


def broken(answer: dict[str, Any]) -> dict[str, Any]:
    """A read that loses the invoice number and the total."""
    return {**answer, "invoice_no": None, "grand_total": "1.00"}


def save_v2(admin: User) -> None:
    with signed_in(admin.email) as client:
        detail = client.get(BASE).json()
        v1 = detail["versions"][0]
        body = {
            "base_version": 1,
            "prompt": v1["prompt"] + "\n\nRead the receipt number carefully.",
            "schema_ext": v1["schema_ext"],
        }
        assert client.post(f"{BASE}/versions", json=body).status_code == 201


def corrected_type(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], corrected: int = 3
) -> None:
    """Spinneys v1 active with five documents, `corrected` of them corrected by their owners."""
    read_by_version(monkeypatch)
    documents = documents_of_v1(people)
    for user, document_id in documents[:corrected]:
        correct(user, document_id)
    save_v2(people[0])


def test_a_broken_prompt_is_refused_with_the_failing_metrics(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    admin = people[0]
    corrected_type(monkeypatch, people)
    good = numbered(CORRECTED)  # v1 reads the corrected invoices right
    reads = read_by_version(monkeypatch, {V1: good, V2: broken(good)})

    with signed_in(admin.email) as client:
        response = client.post(f"{BASE}/versions/2/activate")
        assert response.status_code == 202, response.text
        assert response.json()["status"] == "refused"
        detail = client.get(BASE).json()

    v1, v2 = versions(seeded)
    assert v1.is_active and not v2.is_active  # nothing changed

    # Only the three corrected documents were compared, each read with both versions.
    assert sorted(r["context"].prompt_version for r in reads.requests) == [V1] * 3 + [V2] * 3

    [row] = gates_of(seeded)
    assert row.status == GateStatus.REFUSED and row.baseline_version_id == v1.id
    assert row.tolerance == Decimal("0.0200") and row.finished_at is not None
    scores = row.scores or {}
    assert scores["documents"] == 3
    assert "field_accuracy" in scores["failing"]
    assert scores["baseline"]["field_accuracy"] == 1.0
    assert scores["candidate"]["wrong"]["invoice_no"] == 3
    assert scores["candidate"]["wrong"]["grand_total"] == 3
    dumped = json.dumps(scores)
    for value in (CORRECTED, "1.00", "Example Mart", "BANANA"):
        assert value not in dumped  # ratios, counts and field names only

    # The type page shows the failing metrics on v2.
    shown = detail["versions"][1]["gate"]
    assert shown["status"] == "refused" and shown["baseline_version"] == 1
    failed = [c for c in shown["scores"]["checks"] if c["failed"]]
    assert {c["name"] for c in failed} == set(scores["failing"])
    assert all(c["drop"] > 0.02 for c in failed)

    assert notices(seeded, admin)[-1] == (
        "warning",
        "Spinneys tax invoice · UAE v2 was not switched on",
    )
    assert audit(seeded, "type.activate") == []


def test_the_admin_can_override_a_refusal_with_a_reason(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    admin = people[0]
    corrected_type(monkeypatch, people)
    good = numbered(CORRECTED)
    read_by_version(monkeypatch, {V1: good, V2: broken(good)})

    with signed_in(admin.email) as client:
        assert client.post(f"{BASE}/versions/2/activate").json()["status"] == "refused"
        override = f"{BASE}/versions/2/override"
        assert client.post(override, json={"reason": "  "}).status_code == 422
        # v1 was never refused.
        assert (
            client.post(f"{BASE}/versions/1/override", json={"reason": "x" * 5}).status_code == 409
        )
        response = client.post(override, json={"reason": "Totals are fixed in v3"})
        assert response.status_code == 200, response.text
        assert response.json() == {"previous_version": 1, "active_version": 2}
        # Once switched on, there's nothing left to override.
        assert client.post(override, json={"reason": "again"}).status_code == 409

    v1, v2 = versions(seeded)
    assert v2.is_active and v2.activation == Activation.MANUAL and not v1.is_active
    [row] = gates_of(seeded)
    assert row.status == GateStatus.OVERRIDDEN
    assert row.override_reason == "Totals are fixed in v3" and row.overridden_by == admin.id

    [entry] = audit(seeded, "type.activate_override")
    assert entry.actor_id == admin.id
    assert entry.details["reason"] == "Totals are fixed in v3"
    assert entry.details["gate_status"] == "refused"
    assert "field_accuracy" in entry.details["failing"]
    assert (entry.details["from_version"], entry.details["to_version"]) == (1, 2)


def test_a_version_as_good_as_the_active_one_is_switched_on(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    admin = people[0]
    corrected_type(monkeypatch, people)
    good = numbered(CORRECTED)
    read_by_version(monkeypatch, {V1: good, V2: good})

    with signed_in(admin.email) as client:
        response = client.post(f"{BASE}/versions/2/activate")
    assert response.json()["status"] == "passed"
    _, v2 = versions(seeded)
    assert v2.is_active and v2.activation == Activation.MANUAL
    [entry] = audit(seeded, "type.activate")
    assert entry.actor_id == admin.id
    assert entry.details == {"key": KEY, "from_version": 1, "to_version": 2, "gate": "passed"}
    assert notices(seeded, admin)[-1] == ("info", "Spinneys tax invoice · UAE v2 is now active")


def test_too_few_reviewed_invoices_switch_it_on_untested(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    corrected_type(monkeypatch, people, corrected=2)
    reads = read_by_version(monkeypatch)

    with signed_in(people[0].email) as client:
        response = client.post(f"{BASE}/versions/2/activate")
    body = response.json()
    assert body["status"] == "untested"
    assert body["scores"]["untested_reason"] == "too_few_documents"
    assert body["scores"]["documents"] == 2
    assert reads.requests == []  # no model calls
    assert versions(seeded)[1].is_active


def test_the_minimum_is_a_setting(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    corrected_type(monkeypatch, people, corrected=2)
    good = numbered(CORRECTED)
    read_by_version(monkeypatch, {V1: good, V2: broken(good)})
    monkeypatch.setenv("TYPE_GATE_MIN_DOCS", "2")
    get_settings.cache_clear()
    try:
        with signed_in(people[0].email) as client:
            assert client.post(f"{BASE}/versions/2/activate").json()["status"] == "refused"
    finally:
        monkeypatch.delenv("TYPE_GATE_MIN_DOCS")
        get_settings.cache_clear()


def test_a_test_that_breaks_fails_and_can_be_overridden(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    corrected_type(monkeypatch, people)

    def explode(*args: object) -> None:
        raise RuntimeError("secret document text")

    monkeypatch.setattr(shadow, "trial_read", explode)
    with signed_in(people[0].email) as client:
        body = client.post(f"{BASE}/versions/2/activate").json()
        assert (body["status"], body["error"]) == ("failed", "RuntimeError")
        assert not versions(seeded)[1].is_active
        response = client.post(f"{BASE}/versions/2/override", json={"reason": "Worker was down"})
        assert response.status_code == 200
    [entry] = audit(seeded, "type.activate_override")
    assert entry.details["gate_status"] == "failed" and entry.details["error"] == "RuntimeError"


def spinneys_id(db: Session) -> uuid.UUID:
    return db.scalars(select(InvoiceType.id).where(InvoiceType.key == KEY)).one()


def test_one_test_per_type_at_a_time_and_a_stale_one_is_replaced(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    corrected_type(monkeypatch, people, corrected=0)
    _, v2 = versions(seeded)
    with system_session() as db:
        db.add(
            TypeVersionGate(type_id=spinneys_id(db), version_id=v2.id, tolerance=Decimal("0.02"))
        )
        db.commit()

    with signed_in(people[0].email) as client:
        response = client.post(f"{BASE}/versions/2/activate")
        assert response.status_code == 409
        assert response.json()["detail"] == gate.RUNNING

        with system_session() as db:
            db.execute(
                text("UPDATE type_version_gates SET created_at = now() - interval '2 hours'")
            )
            db.commit()
        response = client.post(f"{BASE}/versions/2/activate")
        assert response.status_code == 202
    stale, fresh = gates_of(seeded)
    assert (stale.status, stale.error) == ("failed", "Stale")
    assert fresh.status == "untested"


def test_a_change_of_active_version_during_the_test_cancels_it(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    corrected_type(monkeypatch, people, corrected=0)
    save_v2(people[0])  # v3
    admin = seeded.get_one(User, people[0].id)
    with system_session() as db:
        row = gate.request_activation(db, admin, KEY, 2)
        gate_id = row.id
        db.commit()
    with system_session() as db:
        activate(db, KEY, 3)  # the admin switched v3 on meanwhile
        db.commit()
    done = gate.finish(gate_id, gate.Result(GateStatus.PASSED, {"failing": []}))
    assert done is not None and done.status == GateStatus.CANCELLED
    assert [v.is_active for v in versions(seeded)] == [False, False, True]
    # A message delivered again does nothing.
    assert gate.finish(gate_id, gate.Result(GateStatus.PASSED, {})) is None


def test_a_user_session_cant_write_gates(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], seeded: Session
) -> None:
    corrected_type(monkeypatch, people, corrected=0)
    _, v2 = versions(seeded)
    type_id = spinneys_id(seeded)
    with user_session(people[1].id) as db, pytest.raises(DBAPIError):
        db.execute(
            text(
                "INSERT INTO type_version_gates (type_id, version_id, tolerance) "
                "VALUES (:t, :v, 0.02)"
            ),
            {"t": type_id, "v": v2.id},
        )
        db.flush()

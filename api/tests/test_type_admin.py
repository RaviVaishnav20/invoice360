"""The admin's Invoice types tab (S-10.3, architecture §5.2, §12): usage per type, versions and
diffs, new versions, activate and roll back (exactly one active version), aliases, the audit log,
and "Test on sample".

The 403 for users and 401 when signed out are covered with every admin endpoint in test_admin.py.
No test calls an AI service: extraction answers come from recorded fixtures.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.models import (
    Activation,
    AuditLog,
    Document,
    Invoice,
    InvoiceType,
    InvoiceTypeAlias,
    InvoiceTypeVersion,
    User,
    UserRole,
)
from app.registry import testing
from app.registry.seed import seed_types
from app.registry.testing import read_result
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import Answer, FakeRouter, extract_fixture, receipt, upload

SCHEMAS = get_settings().schemas_path
KEY = "amazon.ae.tax_invoice"
BASE = f"/admin/types/{KEY}"


@pytest.fixture
def seeded(db: Session) -> Session:
    seed_types(db, SCHEMAS)
    db.commit()
    return db


@pytest.fixture
def admin(seeded: Session) -> User:
    return make_user(seeded, email="root@example.com", name="Root", role=UserRole.ADMIN)


@pytest.fixture
def asha(seeded: Session) -> User:
    return make_user(seeded)


@pytest.fixture
def admin_client(admin: User) -> Iterator[TestClient]:
    with signed_in(admin.email) as c:
        yield c


def active_of(db: Session, key: str = KEY) -> list[int]:
    """The numbers of the type's active versions (should always be exactly one)."""
    db.expire_all()
    return list(
        db.scalars(
            select(InvoiceTypeVersion.version)
            .join(InvoiceType, InvoiceType.id == InvoiceTypeVersion.type_id)
            .where(InvoiceType.key == key, InvoiceTypeVersion.is_active)
        )
    )


def version_row(db: Session, number: int, key: str = KEY) -> InvoiceTypeVersion:
    db.expire_all()
    return db.scalars(
        select(InvoiceTypeVersion)
        .join(InvoiceType, InvoiceType.id == InvoiceTypeVersion.type_id)
        .where(InvoiceType.key == key, InvoiceTypeVersion.version == number)
    ).one()


def audit(db: Session) -> list[tuple[str, dict[str, Any]]]:
    db.expire_all()
    return [(e.action, e.details) for e in db.scalars(select(AuditLog).order_by(AuditLog.at))]


def new_version(client: TestClient, base: int = 1, **changes: Any) -> dict[str, Any]:
    detail = client.get(BASE).json()
    source = next(v for v in detail["versions"] if v["version"] == base)
    body = {
        "base_version": base,
        "prompt": changes.get("prompt", source["prompt"] + "\n\nRead the seller TRN carefully."),
        "schema_ext": changes.get("schema_ext", source["schema_ext"]),
    }
    response = client.post(f"{BASE}/versions", json=body)
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


# --- List and detail ---


def test_the_list_shows_every_type_with_its_active_version(admin_client: TestClient) -> None:
    rows = admin_client.get("/admin/types").json()
    by_key = {r["key"]: r for r in rows}
    assert KEY in by_key and "generic.ae.grocery" in by_key
    row = by_key[KEY]
    assert row["display_name"] and row["family"] == "invoice" and row["origin"] == "seed"
    assert row["status"] == "active" and row["active_version"] == 1
    assert row["documents_processed"] == 0
    assert row["needs_review_pct"] is None and row["last_used_at"] is None


def test_usage_counts_every_users_invoices_and_the_needs_review_share(
    admin_client: TestClient, admin: User, asha: User, owner_engine: Engine
) -> None:
    with signed_in(asha.email) as client:
        for width in (900, 901, 902):  # different files, so none is a duplicate
            upload(client, receipt((width, 1200)))
    with owner_engine.begin() as conn:  # one of them failed the checks; another is old
        ids = conn.scalars(text("SELECT id FROM invoices ORDER BY created_at")).all()
        assert len(ids) == 3
        conn.execute(
            text("""UPDATE invoices SET validation = '{"passed": false}' WHERE id = :id"""),
            {"id": ids[0]},
        )
        conn.execute(
            text("UPDATE invoices SET created_at = now() - interval '40 days' WHERE id = :id"),
            {"id": ids[1]},
        )
    row = next(r for r in admin_client.get("/admin/types").json() if r["key"] == KEY)
    assert row["documents_processed"] == 3
    assert row["recent_documents"] == 2
    assert row["needs_review_pct"] == 50.0
    assert row["last_used_at"] is not None


def test_usage_returns_counts_only(admin: User, seeded: Session) -> None:
    columns = seeded.execute(text("SELECT * FROM admin_type_usage()")).keys()
    assert set(columns) == {
        "type_id",
        "documents_processed",
        "recent_count",
        "recent_needs_review",
        "last_used_at",
    }


def test_the_detail_has_versions_and_aliases(admin_client: TestClient) -> None:
    detail = admin_client.get(BASE).json()
    assert detail["key"] == KEY and detail["country"] == "AE"
    [v1] = detail["versions"]
    assert v1["version"] == 1 and v1["is_active"] and v1["activation"] == "seed"
    assert "{region_rules}" in v1["prompt"] and v1["schema_ext"]
    assert v1["eval_scores"] is None and v1["shadow_results"] is None
    assert "Amazon.ae" in {a["alias"] for a in detail["aliases"]}


def test_an_unknown_key_is_404(admin_client: TestClient) -> None:
    assert admin_client.get("/admin/types/nope.ae.tax_invoice").status_code == 404
    assert admin_client.get("/admin/types/not-a-key").status_code == 422


# --- New versions ---


def test_an_edit_is_saved_as_the_next_version_switched_off(
    admin_client: TestClient, seeded: Session
) -> None:
    v1 = version_row(seeded, 1)
    created = new_version(admin_client)
    assert created["version"] == 2 and not created["is_active"] and created["source"] is None
    v2 = version_row(seeded, 2)
    assert v2.prompt.endswith("Read the seller TRN carefully.")
    assert v2.schema_ext == v1.schema_ext and v2.detection_hints == v1.detection_hints
    assert active_of(seeded) == [1]
    v1_again = version_row(seeded, 1)
    assert (v1_again.prompt, v1_again.schema_ext) == (v1.prompt, v1.schema_ext)
    assert new_version(admin_client, base=1)["version"] == 3  # numbers never repeat
    assert ("type.version_create", {"key": KEY, "version": 2, "from_version": 1}) in audit(seeded)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"prompt": "   "}, "Enter a prompt."),
        ({"prompt": "Read it. {category}"}, "The prompt must keep {region_rules}."),
        ({"schema_ext": {"type": "nonsense"}}, "The extension schema isn't a valid JSON Schema."),
        (
            {"schema_ext": {"properties": {"grand_total": {"type": "boolean"}}}},
            "The extension schema doesn't join",
        ),
    ],
)
def test_a_bad_edit_is_refused(
    admin_client: TestClient, seeded: Session, changes: dict[str, Any], message: str
) -> None:
    v1 = admin_client.get(BASE).json()["versions"][0]
    body = {"base_version": 1, "prompt": v1["prompt"], "schema_ext": v1["schema_ext"], **changes}
    response = admin_client.post(f"{BASE}/versions", json=body)
    assert response.status_code == 400
    assert response.json()["detail"].startswith(message)
    assert len(admin_client.get(BASE).json()["versions"]) == 1
    assert audit(seeded) == []


def test_an_edit_that_changes_nothing_is_refused(admin_client: TestClient) -> None:
    v1 = admin_client.get(BASE).json()["versions"][0]
    body = {"base_version": 1, "prompt": v1["prompt"], "schema_ext": v1["schema_ext"]}
    response = admin_client.post(f"{BASE}/versions", json=body)
    assert response.status_code == 400
    assert response.json()["detail"] == "Nothing changed from version 1."


def test_a_generic_type_gets_a_version_without_an_extension(
    admin_client: TestClient, seeded: Session
) -> None:
    detail = admin_client.get("/admin/types/generic.ae.grocery").json()
    [current] = [v for v in detail["versions"] if v["is_active"]]
    body = {
        "base_version": current["version"],
        "prompt": current["prompt"] + "\nWeighed items: copy the weight.",
        "schema_ext": None,
    }
    response = admin_client.post("/admin/types/generic.ae.grocery/versions", json=body)
    assert response.status_code == 201, response.text
    assert response.json()["version"] == current["version"] + 1


def test_the_diff_shows_what_changed(admin_client: TestClient) -> None:
    ext = admin_client.get(BASE).json()["versions"][0]["schema_ext"]
    ext = {**ext, "description": "Changed in v2"}
    new_version(admin_client, schema_ext=ext)
    diff = admin_client.get(f"{BASE}/diff", params={"from": 1, "to": 2}).json()
    assert diff["from_version"] == 1 and diff["to_version"] == 2
    assert diff["prompt"][:2] == ["--- v1", "+++ v2"]
    assert "+Read the seller TRN carefully." in diff["prompt"]
    assert any(line.startswith("+") and "Changed in v2" in line for line in diff["schema"])
    same = admin_client.get(f"{BASE}/diff", params={"from": 1, "to": 1}).json()
    assert same["prompt"] == [] and same["schema"] == []
    assert admin_client.get(f"{BASE}/diff", params={"from": 1, "to": 9}).status_code == 404


# --- Activate and roll back ---


def test_create_v2_activate_it_and_roll_back_to_v1(
    admin_client: TestClient, seeded: Session
) -> None:
    new_version(admin_client)

    # The regression gate (S-33.1) runs inline here; with no reviewed invoices it switches the
    # version on untested.
    response = admin_client.post(f"{BASE}/versions/2/activate")
    assert response.status_code == 202, response.text
    assert (response.json()["status"], response.json()["baseline_version"]) == ("untested", 1)
    assert active_of(seeded) == [2]
    v2 = version_row(seeded, 2)
    assert v2.activation == Activation.MANUAL and v2.activated_at is not None

    response = admin_client.post(f"{BASE}/rollback")
    assert response.status_code == 200, response.text
    assert response.json() == {"previous_version": 2, "active_version": 1}
    assert active_of(seeded) == [1]
    assert version_row(seeded, 2).rolled_back_at is not None
    assert version_row(seeded, 1).activation == Activation.ROLLBACK

    actions = [(a, d) for a, d in audit(seeded) if a != "type.version_create"]
    assert actions == [
        ("type.activate", {"key": KEY, "from_version": 1, "to_version": 2, "gate": "untested"}),
        ("type.rollback", {"key": KEY, "from_version": 2, "to_version": 1}),
    ]


def test_activating_any_version_keeps_exactly_one_active(
    admin_client: TestClient, seeded: Session
) -> None:
    new_version(admin_client)
    new_version(admin_client)
    for number in (3, 1, 2, 3):
        assert admin_client.post(f"{BASE}/versions/{number}/activate").status_code == 202
        assert active_of(seeded) == [number]
    response = admin_client.post(f"{BASE}/versions/3/activate")
    assert response.status_code == 409
    assert admin_client.post(f"{BASE}/versions/9/activate").status_code == 404
    assert active_of(seeded) == [3]


def test_rollback_skips_rolled_back_versions_then_goes_to_generic(
    admin_client: TestClient, seeded: Session
) -> None:
    new_version(admin_client)
    new_version(admin_client)
    admin_client.post(f"{BASE}/versions/2/activate")
    admin_client.post(f"{BASE}/rollback")  # 2 → 1, 2 is rolled back
    admin_client.post(f"{BASE}/versions/3/activate")
    response = admin_client.post(f"{BASE}/rollback")  # 3 → 1, skipping 2
    assert response.json() == {"previous_version": 3, "active_version": 1}
    response = admin_client.post(f"{BASE}/rollback")  # 1 → generic (S-11.4)
    assert response.json() == {"previous_version": 1, "active_version": None}
    assert active_of(seeded) == []
    assert admin_client.post(f"{BASE}/rollback").status_code == 409  # nothing is active
    # Activating a rolled-back version by hand clears its mark.
    admin_client.post(f"{BASE}/versions/2/activate")
    assert version_row(seeded, 2).rolled_back_at is None
    assert active_of(seeded) == [2]


def test_seeding_again_keeps_the_admins_choice(admin_client: TestClient, seeded: Session) -> None:
    new_version(admin_client)
    admin_client.post(f"{BASE}/versions/2/activate")
    seed_types(seeded, SCHEMAS)
    seeded.commit()
    assert active_of(seeded) == [2]
    admin_client.post(f"{BASE}/rollback")
    seed_types(seeded, SCHEMAS)
    seeded.commit()
    assert active_of(seeded) == [1]


def test_resolution_uses_the_version_the_admin_activated(
    admin_client: TestClient, asha: User, seeded: Session
) -> None:
    new_version(admin_client)
    admin_client.post(f"{BASE}/versions/2/activate")
    with signed_in(asha.email) as client:
        document_id = upload(client, receipt())
    with user_session(asha.id) as db:
        invoice = db.scalars(select(Invoice).where(Invoice.document_id == document_id)).one()
        assert invoice.type_version_id == version_row(seeded, 2).id


def test_a_user_session_still_cant_write_the_registry(asha: User, seeded: Session) -> None:
    with user_session(asha.id) as db:
        result = db.execute(update(InvoiceTypeVersion).values(is_active=False))
        assert result.rowcount == 0  # type: ignore[attr-defined]
        db.commit()
    assert active_of(seeded) == [1]


# --- Aliases ---


def test_aliases_can_be_added_and_removed(admin_client: TestClient, seeded: Session) -> None:
    response = admin_client.post(f"{BASE}/aliases", json={"alias": "Amazon Gulf Store"})
    assert response.status_code == 201, response.text
    alias = response.json()
    assert alias["alias"] == "Amazon Gulf Store"
    same = {"alias": "AMAZON  gulf store "}
    assert admin_client.post(f"{BASE}/aliases", json=same).status_code == 409
    assert admin_client.post(f"{BASE}/aliases", json={"alias": "!!!"}).status_code == 400
    seeded.expire_all()
    row = seeded.get(InvoiceTypeAlias, uuid.UUID(alias["id"]))
    assert row is not None and row.normalised_alias

    assert admin_client.delete(f"{BASE}/aliases/{alias['id']}").status_code == 204
    assert admin_client.delete(f"{BASE}/aliases/{alias['id']}").status_code == 404
    aliases = {a["alias"] for a in admin_client.get(BASE).json()["aliases"]}
    assert "Amazon Gulf Store" not in aliases
    assert [a for a, _ in audit(seeded)] == ["type.alias_add", "type.alias_remove"]


def test_an_alias_of_another_type_cant_be_removed_through_this_one(
    admin_client: TestClient,
) -> None:
    other = admin_client.get("/admin/types/amazon.in.tax_invoice").json()["aliases"][0]
    assert admin_client.delete(f"{BASE}/aliases/{other['id']}").status_code == 404


# --- Test on sample ---


def fake_test_run(monkeypatch: pytest.MonkeyPatch, answer: Answer) -> FakeRouter:
    """Make "Test on sample" answer with `answer` instead of calling a model."""
    router = FakeRouter(answer)
    monkeypatch.setattr(testing, "get_provider", lambda stage, override=None: router)
    return router


@pytest.fixture(autouse=True)
def no_real_model(monkeypatch: pytest.MonkeyPatch) -> FakeRouter:
    """Every test run in this file answers from a recorded fixture unless a test sets its own."""
    return fake_test_run(monkeypatch, extract_fixture("amazon_ae"))


@pytest.fixture
def admin_invoice(admin_client: TestClient) -> uuid.UUID:
    """One of the admin's own invoices, read with amazon.ae v1."""
    return upload(admin_client, receipt())


def test_the_samples_are_the_admins_own_invoices(
    admin_client: TestClient, admin_invoice: uuid.UUID, asha: User
) -> None:
    with signed_in(asha.email) as client:
        upload(client, receipt())
    samples = admin_client.get("/admin/types/samples").json()
    assert [s["document_id"] for s in samples] == [str(admin_invoice)]
    assert samples[0]["type_key"] == KEY and samples[0]["type_version"] == 1


def test_a_version_is_tested_on_a_sample_without_saving_anything(
    admin_client: TestClient,
    admin: User,
    admin_invoice: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    new_version(admin_client)
    with user_session(admin.id) as db:
        before = db.scalars(select(Invoice).where(Invoice.document_id == admin_invoice)).one()
        snapshot = (before.grand_total, before.type_version_id, before.validation)
        extraction = db.get_one(Document, admin_invoice).extraction
        assert extraction is not None
    answer = {**extract_fixture("amazon_ae"), "grand_total": "1.00"}
    router = fake_test_run(monkeypatch, answer)

    sample = {"document_id": str(admin_invoice)}
    response = admin_client.post(f"{BASE}/versions/2/test", json=sample)
    assert response.status_code == 202, response.text
    result = admin_client.get(f"/admin/type-tests/{response.json()['test_id']}").json()

    assert result["status"] == "done", result
    assert result["version"] == 2 and result["prompt_version"] == f"types/{KEY}/v2"
    assert result["output"]["grand_total"] == "1.00"
    assert result["current"] == extraction["data"]
    assert result["validation"]["passed"] is False  # the total no longer adds up
    assert "Read the seller TRN carefully." in router.requests[0]["system"]
    assert router.requests[0]["context"].prompt_version == f"types/{KEY}/v2"
    with user_session(admin.id) as db:
        after = db.scalars(select(Invoice).where(Invoice.document_id == admin_invoice)).one()
        assert (after.grand_total, after.type_version_id, after.validation) == snapshot
        assert db.get_one(Document, admin_invoice).extraction == extraction


def test_a_failed_test_reports_the_error_class_only(
    admin_client: TestClient, admin_invoice: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_test_run(monkeypatch, RuntimeError("Amazon order 123 for AED 99"))
    sample = {"document_id": str(admin_invoice)}
    response = admin_client.post(f"{BASE}/versions/1/test", json=sample)
    result = admin_client.get(f"/admin/type-tests/{response.json()['test_id']}").json()
    assert result == {**result, "status": "failed", "error": "RuntimeError", "output": None}


def test_another_users_document_cant_be_tested(admin_client: TestClient, asha: User) -> None:
    with signed_in(asha.email) as client:
        document_id = upload(client, receipt())
    response = admin_client.post(f"{BASE}/versions/1/test", json={"document_id": str(document_id)})
    assert response.status_code == 404
    assert response.json() == {"detail": "Pick one of your own invoices."}


def test_a_test_result_is_readable_only_by_its_owner(
    admin_client: TestClient, admin: User, admin_invoice: uuid.UUID, seeded: Session
) -> None:
    sample = {"document_id": str(admin_invoice)}
    response = admin_client.post(f"{BASE}/versions/1/test", json=sample)
    test_id = uuid.UUID(response.json()["test_id"])
    other = make_user(seeded, email="second@example.com", name="Second", role=UserRole.ADMIN)
    assert read_result(test_id, admin.id) is not None
    assert read_result(test_id, other.id) is None
    with signed_in(other.email) as client:
        assert client.get(f"/admin/type-tests/{test_id}").status_code == 404
    assert admin_client.get(f"/admin/type-tests/{uuid.uuid4()}").status_code == 404
    assert audit(seeded) == []  # testing changes nothing, so it isn't audited


def test_a_sample_test_goes_to_the_llm_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(testing.run_test, "apply_async", lambda **kwargs: sent.append(kwargs))
    testing.start_test(uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    assert [call["queue"] for call in sent] == ["llm"]

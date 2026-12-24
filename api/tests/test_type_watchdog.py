"""Hourly watchdog and automatic rollback (S-11.4, architecture §5.4 step 6).

Results are seeded straight into the database: one document + invoice per result, read with the
version under watch. No test calls an AI service.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.models import (
    Activation,
    AuditLog,
    Document,
    DocumentStatus,
    Invoice,
    InvoiceType,
    InvoiceTypeVersion,
    Notification,
    TypeFamily,
    TypeOrigin,
    User,
    UserRole,
)
from app.registry import watchdog
from app.registry.admin import activate, create_version, get_type, system_session
from app.registry.resolve import resolve_type
from app.registry.seed import seed_types
from app.worker import celery_app
from tests.helpers import make_user, signed_in

SCHEMAS = get_settings().schemas_path
KEY = "spinneysae.ae.tax_invoice"
SEEDED = "amazon.ae.tax_invoice"
FAILED_CHECK = {"fields": {"grand_total": [{"check": "totals", "message": "Totals don't add up"}]}}


@pytest.fixture
def seeded(db: Session) -> Session:
    seed_types(db, SCHEMAS)
    db.commit()
    return db


@pytest.fixture
def people(seeded: Session) -> tuple[User, User, User]:
    return (
        make_user(seeded, "admin@example.com", "Admin", role=UserRole.ADMIN),
        make_user(seeded, "asha@example.com", "Asha"),
        make_user(seeded, "ravi@example.com", "Ravi"),
    )


def generated_type() -> uuid.UUID:
    """Spinneys · UAE, generated, with v1 switched on by the background test. Returns v1's id."""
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
        version = InvoiceTypeVersion(
            type_id=type_.id, version=1, prompt="Read a Spinneys invoice.", source=None
        )
        db.add(version)
        db.flush()
        activate(db, KEY, 1, Activation.AUTO)
        db.commit()
        return version.id


@pytest.fixture
def spinneys(people: tuple[User, User, User]) -> uuid.UUID:
    return generated_type()


def seeded_v2_auto() -> tuple[uuid.UUID, uuid.UUID]:
    """The seeded Amazon type with an edited v2 switched on automatically: (v1 id, v2 id)."""
    with system_session() as db:
        type_ = get_type(db, SEEDED)
        v1 = db.scalars(
            select(InvoiceTypeVersion).where(
                InvoiceTypeVersion.type_id == type_.id, InvoiceTypeVersion.version == 1
            )
        ).one()
        v2 = create_version(db, type_, 1, v1.prompt + "\nRead the seller's TRN.", v1.schema_ext)
        activate(db, SEEDED, 2, Activation.AUTO)
        db.commit()
        return v1.id, v2.id


def add_results(
    user: User, version_id: uuid.UUID, good: int = 0, review: int = 0, failed_check: int = 0
) -> None:
    """Seed documents read with `version_id`, in one transaction: `good` processed and clean,
    `review` in needs_review, `failed_check` processed with a failed validator."""
    rows: list[tuple[str, dict[str, Any] | None]] = (
        [(DocumentStatus.PROCESSED, {"fields": {}})] * good
        + [(DocumentStatus.NEEDS_REVIEW, FAILED_CHECK)] * review
        + [(DocumentStatus.PROCESSED, FAILED_CHECK)] * failed_check
    )
    with user_session(user.id) as db:
        for status, validation in rows:
            document = Document(
                user_id=user.id,
                source_channel="upload",
                original_filename="bill.jpg",
                mime="image/jpeg",
                size_bytes=1,
                sha256=uuid.uuid4().hex * 2,
                status=status,
            )
            db.add(document)
            db.flush()
            db.add(
                Invoice(
                    user_id=user.id,
                    document_id=document.id,
                    country="AE",
                    currency="AED",
                    type_version_id=version_id,
                    validation=validation,
                )
            )
        db.commit()


def version_of(key: str, number: int) -> InvoiceTypeVersion:
    with system_session() as db:
        version = db.scalars(
            select(InvoiceTypeVersion)
            .join(InvoiceType, InvoiceType.id == InvoiceTypeVersion.type_id)
            .where(InvoiceType.key == key, InvoiceTypeVersion.version == number)
        ).one()
        db.expunge(version)
        return version


def notifications_of(user: User) -> list[Notification]:
    with user_session(user.id) as db:
        found = list(db.scalars(select(Notification).where(Notification.user_id == user.id)))
        db.expunge_all()
        return found


def audit(db: Session) -> list[AuditLog]:
    db.expire_all()
    return list(db.scalars(select(AuditLog).order_by(AuditLog.at)))


# --- Rolling back ---


def test_a_bad_generated_version_rolls_back_to_generic_and_notifies_admins(
    seeded: Session, people: tuple[User, User, User], spinneys: uuid.UUID
) -> None:
    admin, asha, ravi = people
    add_results(asha, spinneys, good=8, review=2)
    add_results(ravi, spinneys, good=7, failed_check=3)  # counted across users: 5 of 20 bad

    [result] = watchdog.check_all()
    assert (result.key, result.from_version, result.to_version) == (KEY, 1, None)

    v1 = version_of(KEY, 1)
    assert not v1.is_active and v1.rolled_back_at is not None
    assert v1.rollback_reason == {"by": "watchdog", "bad": 5, "window": 20}

    [entry] = [e for e in audit(seeded) if e.action == "type.auto_rollback"]
    assert entry.actor_id is None  # the system
    assert entry.details == {
        "key": KEY,
        "from_version": 1,
        "to_version": None,
        "bad": 5,
        "window": 20,
    }

    [notice] = notifications_of(admin)
    assert notice.title == "Invoice type rolled back: Spinneys · UAE (v1)"
    assert notice.body == (
        "5 of its last 20 documents needed review or failed a check. "
        "New documents now use the generic extractor."
    )
    assert (notice.link, notice.type) == (f"/invoice-types/{KEY}", "warning")
    assert notifications_of(asha) == [] and notifications_of(ravi) == []  # admins only

    # New Spinneys documents fall back to the generic grocery type.
    with user_session(asha.id) as db:
        resolution = resolve_type(
            db,
            {
                "merchant_name": "Spinneys AE",
                "country": "AE",
                "doc_kind": "tax_invoice",
                "category": "grocery",
            },
        )
    assert resolution is not None
    assert (resolution.key, resolution.provisional) == ("generic.ae.grocery", True)


def test_a_bad_version_rolls_back_to_the_earlier_one(
    seeded: Session, people: tuple[User, User, User]
) -> None:
    admin, asha, _ = people
    _, v2 = seeded_v2_auto()
    add_results(asha, v2, good=5, review=7)

    [result] = watchdog.check_all()
    assert (result.key, result.from_version, result.to_version) == (SEEDED, 2, 1)
    v1 = version_of(SEEDED, 1)
    assert v1.is_active and v1.activation == Activation.ROLLBACK.value
    assert version_of(SEEDED, 2).rolled_back_at is not None
    [notice] = notifications_of(admin)
    assert notice.body == (
        "7 of its last 12 documents needed review or failed a check. New documents now use v1."
    )


@pytest.mark.parametrize(
    ("good", "bad", "rolled_back"),
    [
        (16, 4, False),  # exactly 20 %: not more than the limit
        (15, 5, True),  # 25 %
        (1, 8, False),  # 9 documents: fewer than the minimum of 10
        (8, 2, False),  # 10 documents, 20 %
        (7, 3, True),  # 10 documents, 30 %
    ],
)
def test_the_thresholds(
    people: tuple[User, User, User], spinneys: uuid.UUID, good: int, bad: int, rolled_back: bool
) -> None:
    add_results(people[1], spinneys, good=good, review=bad)
    assert bool(watchdog.check_all()) is rolled_back
    assert version_of(KEY, 1).is_active is not rolled_back


def test_only_the_last_window_counts(people: tuple[User, User, User], spinneys: uuid.UUID) -> None:
    add_results(people[1], spinneys, review=10)  # older, all bad
    add_results(people[1], spinneys, good=20)  # the latest 20 are clean
    assert watchdog.check_all() == []
    assert version_of(KEY, 1).is_active


def test_the_thresholds_are_settings(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], spinneys: uuid.UUID
) -> None:
    monkeypatch.setenv("TYPE_WATCHDOG_MIN_DOCS", "3")
    monkeypatch.setenv("TYPE_WATCHDOG_WINDOW", "4")
    monkeypatch.setenv("TYPE_WATCHDOG_MAX_BAD_PCT", "50")
    get_settings.cache_clear()
    try:
        add_results(people[1], spinneys, review=2)
        add_results(people[1], spinneys, good=1, review=2)  # latest 4: 1 good, 3 bad = 75 %
        [result] = watchdog.check_all()
        assert (result.health.recent, result.health.bad) == (4, 3)
    finally:
        get_settings.cache_clear()


def test_versions_a_person_chose_are_left_alone(
    seeded: Session, people: tuple[User, User, User]
) -> None:
    seeded_v1 = version_of(SEEDED, 1)
    assert seeded_v1.activation == Activation.SEED.value
    add_results(people[1], seeded_v1.id, review=20)
    manual = generated_type()
    with system_session() as db:
        version = db.get_one(InvoiceTypeVersion, manual)
        version.activation = Activation.MANUAL.value  # as if the admin switched it on by hand
        db.commit()
    add_results(people[1], manual, review=20)

    assert watchdog.check_all() == []
    assert version_of(SEEDED, 1).is_active and version_of(KEY, 1).is_active
    assert notifications_of(people[0]) == []


def test_running_again_rolls_back_once(
    seeded: Session, people: tuple[User, User, User], spinneys: uuid.UUID
) -> None:
    add_results(people[1], spinneys, review=20)
    assert len(watchdog.check_all()) == 1
    assert watchdog.check_all() == []
    assert watchdog.check_version(KEY, spinneys) is None  # a stale candidate is re-checked
    assert len([e for e in audit(seeded) if e.action == "type.auto_rollback"]) == 1
    assert len(notifications_of(people[0])) == 1


def test_one_failing_version_does_not_stop_the_others(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], spinneys: uuid.UUID
) -> None:
    _, v2 = seeded_v2_auto()
    add_results(people[1], spinneys, review=20)
    add_results(people[1], v2, review=20)
    real = watchdog.check_version

    def flaky(key: str, version_id: uuid.UUID) -> Any:
        if key == SEEDED:
            raise RuntimeError("boom")
        return real(key, version_id)

    monkeypatch.setattr(watchdog, "check_version", flaky)
    assert [r.key for r in watchdog.check_all()] == [KEY]


def test_a_notification_failure_keeps_the_rollback(
    monkeypatch: pytest.MonkeyPatch, people: tuple[User, User, User], spinneys: uuid.UUID
) -> None:
    def down(*args: Any, **kwargs: Any) -> int:
        raise RuntimeError("down")

    monkeypatch.setattr(watchdog, "notify_admins", down)
    add_results(people[1], spinneys, review=20)
    assert len(watchdog.check_all()) == 1
    assert version_of(KEY, 1).rolled_back_at is not None


def test_the_health_function_returns_counts_only(
    seeded: Session, people: tuple[User, User, User], spinneys: uuid.UUID
) -> None:
    add_results(people[1], spinneys, good=3, review=1)
    with system_session() as db:  # app_user with no user in scope sees no invoices directly
        assert db.scalar(select(Invoice.id).limit(1)) is None
        row = db.execute(text("SELECT * FROM type_version_health(:v, 20)"), {"v": spinneys}).one()
    assert set(row._mapping.keys()) == {"total", "recent", "bad"}
    assert tuple(row) == (4, 4, 1)


def test_the_task_runs_every_hour_on_the_maintenance_queue(
    people: tuple[User, User, User], spinneys: uuid.UUID
) -> None:
    entry = celery_app.conf.beat_schedule["type-watchdog"]
    assert entry["task"] == watchdog.TASK_NAME
    assert entry["options"] == {"queue": "maintenance"}
    assert entry["schedule"].minute == {7}
    assert watchdog.TASK_NAME in celery_app.tasks
    add_results(people[1], spinneys, review=20)
    assert watchdog.run_watchdog() == 1


# --- The admin's view ---


@pytest.fixture
def admin_client(people: tuple[User, User, User]) -> Iterator[TestClient]:
    with signed_in(people[0].email) as client:
        yield client


def test_the_admin_sees_the_rollback(
    admin_client: TestClient, people: tuple[User, User, User], spinneys: uuid.UUID
) -> None:
    add_results(people[1], spinneys, review=20)
    watchdog.check_all()

    detail = admin_client.get(f"/admin/types/{KEY}").json()
    assert detail["active_version"] is None
    [v1] = detail["versions"]
    assert v1["rollback_reason"] == {"by": "watchdog", "bad": 20, "window": 20}

    [entry] = [e for e in admin_client.get("/admin/audit").json() if e["action"].startswith("type")]
    assert (entry["action"], entry["actor_name"], entry["actor_email"]) == (
        "type.auto_rollback",
        "System",
        None,
    )


def test_the_admin_can_roll_a_generated_v1_back_to_generic(
    seeded: Session, admin_client: TestClient, spinneys: uuid.UUID
) -> None:
    response = admin_client.post(f"/admin/types/{KEY}/rollback")
    assert response.json() == {"previous_version": 1, "active_version": None}
    assert version_of(KEY, 1).rollback_reason == {"by": "admin"}
    assert admin_client.post(f"/admin/types/{KEY}/rollback").status_code == 409
    # Activating it by hand brings it back.
    assert admin_client.post(f"/admin/types/{KEY}/versions/1/activate").status_code == 202
    assert version_of(KEY, 1).is_active


def test_a_generic_type_keeps_its_only_version(admin_client: TestClient) -> None:
    base = "/admin/types/generic.ae.grocery/rollback"
    assert admin_client.post(base).json() == {"previous_version": 4, "active_version": 3}
    assert admin_client.post(base).json() == {"previous_version": 3, "active_version": 2}
    assert admin_client.post(base).json() == {"previous_version": 2, "active_version": 1}
    response = admin_client.post(base)  # nothing earlier: a generic type never goes to "none"
    assert response.status_code == 409

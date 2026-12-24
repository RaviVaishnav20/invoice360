"""Admin user management and audit log (S-2.3)."""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.passwords import verify_password
from app.config import get_settings
from app.main import app
from app.models import AuditLog, User, UserRole, UserStatus
from app.redis_client import get_redis
from tests.helpers import PASSWORD, login, make_user, signed_in

TEMP_PASSWORD = "temporary pass 1"  # noqa: S105 - test value
COOKIE = get_settings().session_cookie_name
FAKE_ID = str(uuid.uuid4())
TYPE_KEY = "amazon.ae.tax_invoice"

# (method, path, JSON body) of every admin endpoint.
ADMIN_ENDPOINTS: list[tuple[str, str, dict[str, Any] | None]] = [
    ("GET", "/admin/users", None),
    ("GET", "/admin/users/overview", None),  # S-15.1
    (
        "POST",
        "/admin/users",
        {"email": "new@example.com", "display_name": "New", "password": TEMP_PASSWORD},
    ),
    ("POST", f"/admin/users/{FAKE_ID}/disable", None),
    ("POST", f"/admin/users/{FAKE_ID}/enable", None),
    ("POST", f"/admin/users/{FAKE_ID}/reset-password", {"password": TEMP_PASSWORD}),
    ("PUT", f"/admin/users/{FAKE_ID}/role", {"role": "admin"}),
    ("PUT", f"/admin/users/{FAKE_ID}/ai-budget", {"budget_aed": "50"}),  # S-33.2
    ("GET", "/admin/ai-costs", None),  # S-33.2
    ("GET", "/admin/backup", None),  # REVIEW C1
    ("GET", "/admin/audit", None),
    ("GET", "/admin/failed-documents", None),
    ("POST", f"/admin/failed-documents/{FAKE_ID}/retry", None),
    # The Invoice types tab (S-10.3).
    ("GET", "/admin/types", None),
    ("GET", "/admin/types/samples", None),
    ("GET", f"/admin/types/{TYPE_KEY}", None),
    ("GET", f"/admin/types/{TYPE_KEY}/diff?from=1&to=1", None),
    ("POST", f"/admin/types/{TYPE_KEY}/versions", {"base_version": 1, "prompt": "x"}),
    ("POST", f"/admin/types/{TYPE_KEY}/versions/1/activate", None),
    ("POST", f"/admin/types/{TYPE_KEY}/versions/1/override", {"reason": "Checked by hand"}),
    ("POST", f"/admin/types/{TYPE_KEY}/rollback", None),
    ("POST", f"/admin/types/{TYPE_KEY}/versions/1/test", {"document_id": FAKE_ID}),
    ("POST", f"/admin/types/{TYPE_KEY}/aliases", {"alias": "Amazon"}),
    ("DELETE", f"/admin/types/{TYPE_KEY}/aliases/{FAKE_ID}", None),
    ("GET", f"/admin/type-tests/{FAKE_ID}", None),
    # Exchange rates (S-12.1).
    ("GET", "/admin/fx-rates", None),
    (
        "POST",
        "/admin/fx-rates",
        {"currency": "PKR", "rate_date": "2024-03-08", "aed_per_unit": "1"},
    ),
    ("DELETE", f"/admin/fx-rates/{FAKE_ID}", None),
    ("GET", "/admin/fx-rates/convert?on=2024-03-08&from=INR", None),
    # Categories (S-13.1).
    ("POST", "/admin/categories", {"name": "Pets", "default_purchase_nature": "consumable"}),
    ("PATCH", f"/admin/categories/{FAKE_ID}", {"name": "Pets"}),
    ("DELETE", f"/admin/categories/{FAKE_ID}", None),
    # View as (S-15.2).
    ("POST", "/admin/view-as", {"user_id": FAKE_ID}),
    ("DELETE", "/admin/view-as", None),
]


@pytest.fixture
def admin(db: Session) -> User:
    return make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)


@pytest.fixture
def admin_client(admin: User) -> Iterator[TestClient]:
    with signed_in(admin.email) as c:
        yield c


def audit_entries(db: Session) -> list[AuditLog]:
    db.expire_all()
    return list(db.scalars(select(AuditLog).order_by(AuditLog.at)))


def create(client: TestClient, **overrides: Any) -> dict[str, Any]:
    body = {"email": "Test.User@Example.com", "display_name": "Test User"}
    body |= {"password": TEMP_PASSWORD} | overrides
    response = client.post("/admin/users", json=body)
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


# --- Permissions ---------------------------------------------------------------------------


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ENDPOINTS)
def test_a_user_gets_403_on_every_admin_endpoint(
    db: Session, method: str, path: str, body: dict[str, Any] | None
) -> None:
    make_user(db)
    with signed_in("asha@example.com") as client:
        response = client.request(method, path, json=body)
    assert response.status_code == 403
    assert response.json() == {"detail": "Only admins can do this."}
    assert audit_entries(db) == []
    assert db.scalar(select(User).where(User.email == "new@example.com")) is None


@pytest.mark.parametrize(("method", "path", "body"), ADMIN_ENDPOINTS)
def test_signed_out_gets_401_on_every_admin_endpoint(
    clean_state: None, method: str, path: str, body: dict[str, Any] | None
) -> None:
    with TestClient(app) as client:
        assert client.request(method, path, json=body).status_code == 401


def test_every_admin_route_is_covered_by_the_permission_tests() -> None:
    routes = {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        if path.startswith("/admin")
        for method in operations
    }
    covered = {
        (m, p.replace(f"failed-documents/{FAKE_ID}", "failed-documents/{document_id}"))
        for m, p, _ in ADMIN_ENDPOINTS
    }
    covered = {(m, p.replace(f"aliases/{FAKE_ID}", "aliases/{alias_id}")) for m, p in covered}
    covered = {(m, p.replace(f"type-tests/{FAKE_ID}", "type-tests/{test_id}")) for m, p in covered}
    covered = {(m, p.replace(f"fx-rates/{FAKE_ID}", "fx-rates/{rate_id}")) for m, p in covered}
    covered = {
        (m, p.replace(f"categories/{FAKE_ID}", "categories/{category_id}")) for m, p in covered
    }
    covered = {
        (m, p.replace(TYPE_KEY, "{key}").replace("versions/1/", "versions/{number}/").split("?")[0])
        for m, p in covered
    }
    covered = {(m, p.replace(FAKE_ID, "{user_id}")) for m, p in covered}
    assert routes == covered


# --- Actions -------------------------------------------------------------------------------


def test_list_users(admin_client: TestClient, admin: User, db: Session) -> None:
    make_user(db)
    users = admin_client.get("/admin/users").json()
    assert [u["email"] for u in users] == ["root@example.com", "asha@example.com"]
    assert set(users[0]) == {
        "id",
        "email",
        "display_name",
        "role",
        "status",
        "must_change_password",
        "created_at",
    }


def test_create_user_then_they_sign_in_and_must_change_password(
    admin_client: TestClient, admin: User, db: Session
) -> None:
    created = create(admin_client)
    assert created["email"] == "test.user@example.com"
    assert created["role"] == "user"
    assert created["status"] == "active"
    assert created["must_change_password"] is True
    assert "password" not in created and "password_hash" not in created

    with signed_in("test.user@example.com", TEMP_PASSWORD) as client:
        assert client.get("/auth/me").json()["must_change_password"] is True
        response = client.post(
            "/auth/password",
            json={"current_password": TEMP_PASSWORD, "new_password": "my own password"},
        )
        assert response.status_code == 200
        assert response.json()["must_change_password"] is False

    with TestClient(app) as client:
        assert login(client, "test.user@example.com", TEMP_PASSWORD).status_code == 401
        assert login(client, "test.user@example.com", "my own password").status_code == 200

    [entry] = audit_entries(db)
    assert entry.action == "user.create"
    assert entry.actor_id == admin.id
    assert str(entry.target_user_id) == created["id"]
    assert entry.details == {"email": "test.user@example.com", "role": "user"}
    assert TEMP_PASSWORD not in str(entry.details)


def test_create_user_as_admin(admin_client: TestClient) -> None:
    assert create(admin_client, role="admin")["role"] == "admin"


def test_create_user_rejects_duplicates_and_bad_input(
    admin_client: TestClient, db: Session
) -> None:
    create(admin_client)
    response = admin_client.post(
        "/admin/users",
        json={"email": "TEST.user@example.com", "display_name": "Again", "password": TEMP_PASSWORD},
    )
    assert response.status_code == 409
    bad = [
        {"email": "not-an-email", "display_name": "X", "password": TEMP_PASSWORD},
        {"email": "x@example.com", "display_name": "X", "password": "short"},
        {"email": "x@example.com", "display_name": "   ", "password": TEMP_PASSWORD},
        {"email": "x@example.com", "display_name": "X", "password": TEMP_PASSWORD, "role": "root"},
    ]
    for body in bad:
        assert admin_client.post("/admin/users", json=body).status_code == 422, body
    assert len(audit_entries(db)) == 1


def test_disable_ends_every_session_and_blocks_sign_in(
    admin_client: TestClient, admin: User, db: Session
) -> None:
    user = make_user(db)
    phone, laptop = signed_in(user.email), signed_in(user.email)
    try:
        response = admin_client.post(f"/admin/users/{user.id}/disable")
        assert response.status_code == 200
        assert response.json()["status"] == "disabled"
        # The sessions are gone from Redis straight away, not only on the next request.
        assert get_redis().get(f"user_sessions:{user.id}") is None
        assert len(get_redis().keys("session:*")) == 1  # the admin's
        assert phone.get("/auth/me").status_code == 401
        assert laptop.get("/auth/me").status_code == 401
    finally:
        phone.close()
        laptop.close()
    with TestClient(app) as client:
        assert login(client, user.email).status_code == 403

    [entry] = audit_entries(db)
    assert (entry.action, entry.actor_id, entry.target_user_id) == (
        "user.disable",
        admin.id,
        user.id,
    )


def test_enable(admin_client: TestClient, db: Session) -> None:
    user = make_user(db, status=UserStatus.DISABLED)
    response = admin_client.post(f"/admin/users/{user.id}/enable")
    assert response.status_code == 200
    assert response.json()["status"] == "active"
    with TestClient(app) as client:
        assert login(client, user.email).status_code == 200
    assert [e.action for e in audit_entries(db)] == ["user.enable"]


def test_reset_password(admin_client: TestClient, db: Session) -> None:
    user = make_user(db)
    old = signed_in(user.email)
    for _ in range(5):
        login(old, user.email, "wrong")  # locked out
    try:
        response = admin_client.post(
            f"/admin/users/{user.id}/reset-password", json={"password": TEMP_PASSWORD}
        )
        assert response.status_code == 200
        assert response.json()["must_change_password"] is True
        assert TEMP_PASSWORD not in response.text
        assert old.get("/auth/me").status_code == 401
    finally:
        old.close()

    db.refresh(user)
    assert verify_password(user.password_hash, TEMP_PASSWORD)
    with TestClient(app) as client:
        assert login(client, user.email).status_code == 401  # old password
        # The reset also lifts the lockout, so the new password works at once.
        assert login(client, user.email, TEMP_PASSWORD).status_code == 200

    [entry] = audit_entries(db)
    assert entry.action == "user.reset_password"
    assert entry.details == {}


def test_change_role(admin_client: TestClient, admin: User, db: Session) -> None:
    user = make_user(db)
    with signed_in(user.email) as client:
        response = admin_client.put(f"/admin/users/{user.id}/role", json={"role": "admin"})
        assert response.status_code == 200
        assert response.json()["role"] == "admin"
        assert client.get("/auth/me").status_code == 401  # signs in again with the new role
    with signed_in(user.email) as client:
        assert client.get("/admin/users").status_code == 200

    bad = admin_client.put(f"/admin/users/{user.id}/role", json={"role": "boss"})
    assert bad.status_code == 422
    [entry] = audit_entries(db)
    assert entry.action == "user.role_change"
    assert entry.details == {"from": "user", "to": "admin"}


@pytest.mark.parametrize(
    ("method", "action", "body"),
    [
        ("POST", "disable", None),
        ("POST", "reset-password", {"password": TEMP_PASSWORD}),
        ("PUT", "role", {"role": "user"}),
    ],
)
def test_admin_cannot_act_on_their_own_account(
    admin_client: TestClient,
    admin: User,
    db: Session,
    method: str,
    action: str,
    body: dict[str, Any] | None,
) -> None:
    response = admin_client.request(method, f"/admin/users/{admin.id}/{action}", json=body)
    assert response.status_code == 400
    db.refresh(admin)
    assert (admin.role, admin.status) == ("admin", "active")
    assert verify_password(admin.password_hash, PASSWORD)
    assert audit_entries(db) == []


def test_unknown_user_is_404(admin_client: TestClient) -> None:
    assert admin_client.post(f"/admin/users/{FAKE_ID}/disable").status_code == 404
    assert admin_client.post("/admin/users/not-a-uuid/disable").status_code == 422


def test_audit_log_lists_every_action_newest_first(
    admin_client: TestClient, admin: User, db: Session
) -> None:
    created = create(admin_client)
    uid = created["id"]
    admin_client.post(f"/admin/users/{uid}/disable")
    admin_client.post(f"/admin/users/{uid}/enable")
    admin_client.post(f"/admin/users/{uid}/reset-password", json={"password": TEMP_PASSWORD})
    admin_client.put(f"/admin/users/{uid}/role", json={"role": "admin"})

    entries = admin_client.get("/admin/audit").json()
    assert [e["action"] for e in entries] == [
        "user.role_change",
        "user.reset_password",
        "user.enable",
        "user.disable",
        "user.create",
    ]
    assert all(e["actor_email"] == "root@example.com" for e in entries)
    assert all(e["target_email"] == "test.user@example.com" for e in entries)
    assert entries[0]["target_name"] == "Test User"
    assert len(admin_client.get("/admin/audit?limit=2").json()) == 2
    assert admin_client.get("/admin/audit?limit=0").status_code == 422

"""Admin "view as" a user, read-only (S-15.2, architecture §13).

While viewing, the admin's session sees the user's Overview, Invoices and Recurring tab exactly as
the user does, read from the admin spending views as `app_admin`; every other endpoint, every
write included, returns 403; and the start and end are in the audit log.
"""

import datetime as dt
import re
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select, update
from sqlalchemy.orm import Session

from app.config import APP_ADMIN_ROLE, get_settings
from app.db import get_engine, user_session
from app.fx.rates import set_manual
from app.main import app
from app.models import AuditLog, Document, Invoice, User, UserRole
from app.overview import service
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in
from tests.test_overview import (  # noqa: F401 - fixtures
    TODAY,
    add_duplicate_document,
    add_invoice,
    add_near_duplicate,
    asha,
    sample,
)

FAKE_ID = "00000000-0000-0000-0000-000000000001"
NOT_WHILE_VIEWING = {"detail": "Not available while viewing as another user."}

# What answers during view-as; everything else signed-in returns 403.
ALLOWED = {
    ("GET", "/auth/me"),
    ("DELETE", "/admin/view-as"),
    ("GET", "/overview"),
    ("GET", "/overview/options"),  # S-34.4
    ("GET", "/invoices"),
    ("GET", "/invoices/facets"),
    ("GET", "/invoices/{invoice_id}"),
    ("GET", "/recurring"),  # S-21.1
    ("GET", "/recurring/products/{product_id}/prices"),  # S-21.2
    ("GET", "/trips"),  # S-22.3
    ("GET", "/trips/{trip_id}"),  # S-22.3
    ("GET", "/trips/for-invoice/{invoice_id}"),  # S-22.3
    ("GET", "/insights/dining"),  # S-23.1
    ("GET", "/insights/merchants"),  # S-23.1
    ("GET", "/insights/tax"),  # S-23.2
    ("GET", "/insights/tax.csv"),  # S-23.2
    ("GET", "/insights/changes"),  # S-34.17: spending only
    ("GET", "/export.xlsx"),  # S-33.4: spending only
    ("GET", "/export.zip"),  # S-33.4: spending only
}
# Need no session at all.
PUBLIC = {("GET", "/health"), ("POST", "/auth/login"), ("POST", "/auth/logout")}
# Answer for themselves (S-16.4): the share target redirects instead of returning 403 (tested
# below), and the Shortcut upload uses a token, not the session. Google's return to the app
# (S-30.2) redirects to Settings too, storing nothing (tests/test_connected_accounts.py).
OWN_ANSWER = {
    ("POST", "/share"),
    ("POST", "/upload-token/documents"),
    ("GET", "/oauth/google/callback"),
}


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "today", lambda *_: TODAY)


@pytest.fixture
def admin(db: Session) -> User:
    return make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)


@pytest.fixture
def admin_client(admin: User) -> Iterator[TestClient]:
    with signed_in(admin.email) as c:
        yield c


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:  # noqa: F811 - the imported fixture
    with signed_in(asha.email) as c:
        yield c


@pytest.fixture
def viewing(admin_client: TestClient, asha: User) -> TestClient:  # noqa: F811
    """The admin's client, viewing as Asha."""
    response = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert response.status_code == 200, response.text
    return admin_client


def audit(db: Session) -> list[AuditLog]:
    db.expire_all()
    return list(db.scalars(select(AuditLog).order_by(AuditLog.at)))


def api_routes() -> set[tuple[str, str]]:
    return {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    }


def concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", FAKE_ID, path)


# --- Starting and ending ---


def test_start_and_end_are_audited(
    db: Session,
    admin: User,
    asha: User,  # noqa: F811
    admin_client: TestClient,
) -> None:
    started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert started.status_code == 200
    assert started.json() == {"id": str(asha.id), "display_name": "Asha"}
    me = admin_client.get("/auth/me").json()
    assert me["id"] == str(admin.id)
    assert me["view_as"] == {"id": str(asha.id), "display_name": "Asha"}

    assert admin_client.delete("/admin/view-as").status_code == 204
    assert admin_client.get("/auth/me").json()["view_as"] is None
    assert admin_client.get("/admin/users").status_code == 200  # back to normal

    entries = audit(db)
    assert [(e.action, e.actor_id, e.target_user_id) for e in entries] == [
        ("view_as.start", admin.id, asha.id),
        ("view_as.end", admin.id, asha.id),
    ]
    assert isinstance(entries[1].details["duration_seconds"], int)


def test_ending_when_not_viewing_does_nothing(db: Session, admin_client: TestClient) -> None:
    assert admin_client.delete("/admin/view-as").status_code == 204
    assert audit(db) == []


def test_signing_out_ends_view_as(
    db: Session,
    admin: User,
    viewing: TestClient,
) -> None:
    assert viewing.post("/auth/logout").status_code == 204
    assert [e.action for e in audit(db)] == ["view_as.start", "view_as.end"]
    with signed_in(admin.email) as again:
        assert again.get("/auth/me").json()["view_as"] is None


def test_cant_view_yourself_or_a_missing_user(
    db: Session, admin: User, admin_client: TestClient
) -> None:
    assert admin_client.post("/admin/view-as", json={"user_id": str(admin.id)}).status_code == 400
    assert admin_client.post("/admin/view-as", json={"user_id": FAKE_ID}).status_code == 404
    assert audit(db) == []


def test_view_as_is_per_session(admin: User, viewing: TestClient) -> None:
    with signed_in(admin.email) as other_tab_session:
        assert other_tab_session.get("/auth/me").json()["view_as"] is None
        assert other_tab_session.get("/admin/users").status_code == 200


def test_a_demoted_admin_stops_viewing(db: Session, admin: User, viewing: TestClient) -> None:
    db.execute(update(User).where(User.id == admin.id).values(role=UserRole.USER))
    db.commit()
    me = viewing.get("/auth/me").json()
    assert me["view_as"] is None


# --- Everything outside spending is refused ---


def test_the_allowlist_and_public_routes_exist() -> None:
    assert api_routes() >= ALLOWED | PUBLIC


@pytest.mark.parametrize(
    "route", sorted(api_routes() - ALLOWED - PUBLIC - OWN_ANSWER), ids=lambda r: f"{r[0]} {r[1]}"
)
def test_every_other_endpoint_returns_403(
    db: Session, viewing: TestClient, route: tuple[str, str]
) -> None:
    method, path = route
    before = len(audit(db))
    response = viewing.request(method, concrete(path), json={})
    assert response.status_code == 403, (method, path, response.text)
    assert response.json() == NOT_WHILE_VIEWING
    assert len(audit(db)) == before  # nothing was done


def test_sharing_into_the_app_while_viewing_stores_nothing(
    db: Session,
    asha: User,  # noqa: F811
    viewing: TestClient,
) -> None:
    jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + bytes(64)
    response = viewing.post(
        "/share", files=[("files", ("a.jpg", jpeg, "image/jpeg"))], follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/upload?shared=failed"
    with user_session(asha.id) as session:
        assert session.scalar(select(func.count()).select_from(Document)) == 0


def test_an_invoice_edit_is_refused_and_changes_nothing(
    db: Session,
    asha: User,  # noqa: F811
    viewing: TestClient,
) -> None:
    invoice_id = add_invoice(asha.id, date=TODAY, total="10.00")
    detail = viewing.get(f"/invoices/{invoice_id}").json()
    body = {"merchant": "Changed", "grand_total": "99.00"}
    assert viewing.put(f"/invoices/{invoice_id}", json=body).status_code == 403
    assert viewing.post(f"/invoices/{invoice_id}/approve").status_code == 403
    assert viewing.get(f"/invoices/{invoice_id}").json() == detail


def test_cant_switch_to_another_user_without_exiting(
    db: Session, admin: User, viewing: TestClient
) -> None:
    ravi = make_user(db, email="ravi@example.com", name="Ravi")
    response = viewing.post("/admin/view-as", json={"user_id": str(ravi.id)})
    assert response.status_code == 403
    assert viewing.get("/auth/me").json()["view_as"]["display_name"] == "Asha"


# --- The admin sees what the user sees ---


@pytest.fixture
def inr_display(db: Session, asha: User, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Asha shows totals in INR, with a manual rate old enough to cover the sample."""
    monkeypatch.setattr(get_settings(), "fx_max_age_days", 1000)
    with system_session() as system:
        set_manual(system, "INR", dt.date(2025, 6, 1), Decimal("0.044"))
        system.commit()
    db.execute(update(User).where(User.id == asha.id).values(display_currency="INR"))
    db.commit()


OVERVIEW_QUERIES = [
    "",
    "?date_from=2025-01-01&date_to=2026-12-31",
    "?country=IN",
    "?date_from=2026-12-01&date_to=2026-12-31&country=AE",
]


@pytest.mark.parametrize("query", OVERVIEW_QUERIES)
def test_overview_matches_the_users_own(
    sample: dict[str, uuid.UUID],  # noqa: F811
    inr_display: None,
    asha_client: TestClient,
    viewing: TestClient,
    query: str,
) -> None:
    own = asha_client.get(f"/overview{query}")
    seen = viewing.get(f"/overview{query}")
    assert own.status_code == seen.status_code == 200
    assert seen.json() == own.json()
    assert own.json()["display_currency"] == "INR"


def test_possible_duplicates_match_the_users_own(
    asha: User,  # noqa: F811
    asha_client: TestClient,
    viewing: TestClient,
) -> None:
    """Near-duplicates only, never exact re-uploads, read from the documents view (S-17.4)."""
    add_near_duplicate(asha.id)
    add_duplicate_document(asha.id)
    own = asha_client.get("/overview").json()["alerts"]
    assert own["possible_duplicates"] == 1
    assert viewing.get("/overview").json()["alerts"] == own


def test_suggested_duplicates_match_the_users_own(
    asha: User,  # noqa: F811
    asha_client: TestClient,
    viewing: TestClient,
) -> None:
    """A suggested duplicate (S-36.4) still counts, and is a possible duplicate in both."""
    original = add_invoice(asha.id, date=dt.date(2026, 12, 15), total="50.00")
    suggested = add_invoice(asha.id, date=dt.date(2026, 12, 15), total="50.00")
    with user_session(asha.id) as db:
        documents = {
            i.id: i.document_id
            for i in db.scalars(select(Invoice).where(Invoice.id.in_([original, suggested])))
        }
        found = db.get(Document, documents[suggested])
        assert found is not None
        found.possible_duplicate_of = documents[original]
        db.commit()
    own = asha_client.get("/overview").json()
    assert own["alerts"]["possible_duplicates"] == 1
    seen = viewing.get("/overview").json()
    assert seen["alerts"] == own["alerts"]
    assert seen["cards"]["in_range"] == own["cards"]["in_range"]
    listed = viewing.get("/invoices", params={"status": "duplicate"}).json()
    assert [row["id"] for row in listed["items"]] == [str(suggested)]


def test_overview_category_drill_down_matches(
    sample: dict[str, uuid.UUID],  # noqa: F811
    asha_client: TestClient,
    viewing: TestClient,
) -> None:
    items = asha_client.get("/overview").json()["categories"]["items"]
    parent = next(i["id"] for i in items if i["has_children"])
    query = f"/overview?category_id={parent}"
    assert viewing.get(query).json() == asha_client.get(query).json()


INVOICE_QUERIES = [
    "",
    "?category=grocery",
    "?sort=category&order=asc",
    "?sort=merchant&order=asc",
    "?sort=total&order=asc",
    "?q=carre",
    "?country=IN",
    "?status=needs_review",
    "?date_from=2026-12-01&limit=2&offset=1",
]


@pytest.mark.parametrize("query", INVOICE_QUERIES)
def test_invoice_list_matches_the_users_own(
    sample: dict[str, uuid.UUID],  # noqa: F811
    asha_client: TestClient,
    viewing: TestClient,
    query: str,
) -> None:
    own = asha_client.get(f"/invoices{query}")
    assert own.status_code == 200
    assert viewing.get(f"/invoices{query}").json() == own.json()


def test_facets_match_the_users_own(
    sample: dict[str, uuid.UUID],  # noqa: F811
    asha_client: TestClient,
    viewing: TestClient,
) -> None:
    assert viewing.get("/invoices/facets").json() == asha_client.get("/invoices/facets").json()


def test_only_the_viewed_users_invoices_show(
    db: Session,
    asha: User,  # noqa: F811
    viewing: TestClient,
) -> None:
    ravi = make_user(db, email="ravi@example.com", name="Ravi")
    mine = add_invoice(asha.id, date=TODAY, total="10.00")
    theirs = add_invoice(ravi.id, date=TODAY, total="20.00")
    listed = [row["id"] for row in viewing.get("/invoices").json()["items"]]
    assert listed == [str(mine)]
    assert viewing.get(f"/invoices/{theirs}").status_code == 404


def test_detail_shows_spending_fields_only(
    sample: dict[str, uuid.UUID],  # noqa: F811
    asha: User,  # noqa: F811
    asha_client: TestClient,
    viewing: TestClient,
) -> None:
    invoice_id = sample["a"]
    with user_session(asha.id) as db:
        invoice = db.get(Invoice, invoice_id)
        assert invoice is not None
        invoice.card_last4 = "4321"
        invoice.payment_method = "card"
        invoice.invoice_no = "INV-7"
        invoice.extras = {"category": "Groceries", "loyalty_no": "secret"}
        invoice.validation = {"passed": True, "checks": {}, "fields": {}}
        db.commit()

    own = asha_client.get(f"/invoices/{invoice_id}").json()
    seen = viewing.get(f"/invoices/{invoice_id}").json()
    assert own["card_last4"] == "4321"
    assert seen["card_last4"] is None
    assert seen["extras"] == {}
    assert seen["validation"] is None
    assert seen["corrections_count"] == 0
    assert "secret" not in str(seen) and "4321" not in str(seen)
    for key in ("payment_method", "invoice_no", "grand_total", "grand_total_aed", "merchant"):
        assert seen[key] == own[key], key
    assert seen["grand_total_display"] == own["grand_total_display"]

    def spending(line: dict[str, Any]) -> dict[str, Any]:
        hidden = {"hsn_code", "extras", "category_source"}
        return {k: v for k, v in line.items() if k not in hidden}

    assert [spending(line) for line in seen["line_items"]] == [
        spending(line) for line in own["line_items"]
    ]
    assert [line["category"] for line in seen["line_items"]] == [
        "Groceries > Dairy",
        "Groceries > Produce",
        None,
    ]


# --- Data comes only from the views ---

_RELATION = re.compile(r'\b(?:FROM|JOIN)\s+"?([a-z_][a-z0-9_]*)"?', re.IGNORECASE)
_CTES = {"included", "lines", "items", "split", "purchases", "category_roots"}  # S-34.4, S-35.8


@pytest.fixture
def statements() -> Iterator[list[str]]:
    seen: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        seen.append(statement)

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def test_spending_reads_come_only_from_the_views(
    sample: dict[str, uuid.UUID],  # noqa: F811
    inr_display: None,
    viewing: TestClient,
    statements: list[str],
) -> None:
    items = viewing.get("/overview").json()["categories"]["items"]
    parent = next(i["id"] for i in items if i["has_children"])
    for path in (
        f"/overview?category_id={parent}",
        "/invoices?q=carre&sort=merchant",
        "/invoices/facets",
        f"/invoices/{sample['a']}",
    ):
        assert viewing.get(path).status_code == 200, path

    switches = [s for s in statements if s.strip() == f"SET LOCAL ROLE {APP_ADMIN_ROLE}"]
    assert len(switches) >= 5  # one per spending read
    read = {name for s in statements for name in _RELATION.findall(s)}
    # `users` is read for the session and the viewed user, before the switch to app_admin.
    outside = read - _CTES - {"users"}
    assert outside, "no spending reads were captured"
    assert all(name.startswith("admin_spending_") for name in outside), outside


def test_users_table_is_read_only_before_switching(
    sample: dict[str, uuid.UUID],  # noqa: F811
    viewing: TestClient,
    statements: list[str],
) -> None:
    viewing.get("/overview")
    switched = False
    for statement in statements:
        if statement.strip() == f"SET LOCAL ROLE {APP_ADMIN_ROLE}":
            switched = True
        elif switched:
            assert "users" not in _RELATION.findall(statement), statement

"""The category tree (S-13.1, architecture §11)."""

import importlib.util
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.db import user_session
from app.models import AuditLog, Category, User, UserRole
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in

MIGRATION = Path(__file__).parents[1] / "migrations" / "versions" / "0022_categories.py"

# Permissions (403 for a user, 401 signed out) are covered with every admin route in test_admin.py.


def load_migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("categories_migration", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def seeded(db: Session) -> None:
    """The tree the migration seeds (the test database is emptied before every test)."""
    with system_session() as system:
        load_migration().seed(system.connection())
        system.commit()


@pytest.fixture
def people(db: Session) -> tuple[User, User]:
    return (
        make_user(db, "admin@example.com", "Admin", role=UserRole.ADMIN),
        make_user(db, "asha@example.com", "Asha"),
    )


@pytest.fixture
def admin(people: tuple[User, User], seeded: None) -> Iterator[TestClient]:
    with signed_in("admin@example.com") as client:
        yield client


@pytest.fixture
def asha(people: tuple[User, User], seeded: None) -> Iterator[TestClient]:
    with signed_in("asha@example.com") as client:
        yield client


def by_name(client: TestClient) -> dict[str, dict[str, Any]]:
    response = client.get("/categories")
    assert response.status_code == 200, response.text
    return {c["name"]: c for c in response.json()}


def audit(db: Session) -> list[str]:
    db.expire_all()
    return [e.action for e in db.scalars(select(AuditLog).order_by(AuditLog.at))]


# --- The seeded tree -----------------------------------------------------------------------


def test_the_tree_is_seeded_in_order(asha: TestClient) -> None:
    rows = asha.get("/categories").json()
    top = [c["name"] for c in rows if c["parent_id"] is None]
    assert top == [
        "Groceries",
        "Dining",
        "Electronics",
        "Appliances",
        "Fashion",
        "Health and pharmacy",
        "Home",
        "Fuel and transport",
        "Travel",
        "Utilities and telecom",
        "Subscriptions",
        "Education",
        "Bank and transfer fees",
        "Cash",
        "Transfers to others",
        "Other",
    ]
    names = {c["id"]: c["name"] for c in rows}
    children: dict[str, list[str]] = {}
    for c in rows:
        if c["parent_id"]:
            children.setdefault(names[c["parent_id"]], []).append(c["name"])
    assert children == {
        "Groceries": ["Dairy", "Produce", "Bakery", "Household"],
        "Electronics": ["TV", "Laptop", "Phone", "Accessories"],
    }


def test_every_category_has_a_default_purchase_nature(asha: TestClient) -> None:
    natures = {c["name"]: c["default_purchase_nature"] for c in asha.get("/categories").json()}
    assert natures["Groceries"] == "consumable"
    assert natures["Dining"] == "dining"
    assert natures["Laptop"] == "durable"
    assert natures["Travel"] == "travel"
    assert natures["Bank and transfer fees"] == "fee"
    assert natures["Subscriptions"] == "service"
    assert all(natures.values())


def test_signed_out_cannot_read_the_tree(clean_state: None) -> None:
    from app.main import app

    with TestClient(app) as client:
        assert client.get("/categories").status_code == 401


# --- The admin edits the tree --------------------------------------------------------------


def test_admin_adds_renames_moves_and_removes_a_category(admin: TestClient, db: Session) -> None:
    home = by_name(admin)["Home"]
    created = admin.post(
        "/admin/categories",
        json={
            "parent_id": home["id"],
            "name": "  Furniture ",
            "default_purchase_nature": "durable",
        },
    )
    assert created.status_code == 201, created.text
    furniture = created.json()
    assert (furniture["name"], furniture["parent_id"], furniture["position"]) == (
        "Furniture",
        home["id"],
        0,
    )
    second = admin.post(
        "/admin/categories",
        json={"parent_id": home["id"], "name": "Decor", "default_purchase_nature": "durable"},
    ).json()
    assert second["position"] == 1

    renamed = admin.patch(
        f"/admin/categories/{furniture['id']}",
        json={"name": "Furniture and fittings", "default_purchase_nature": "consumable"},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Furniture and fittings"
    assert renamed.json()["default_purchase_nature"] == "consumable"
    assert renamed.json()["parent_id"] == home["id"]  # not sent: unchanged

    moved = admin.patch(f"/admin/categories/{furniture['id']}", json={"parent_id": None})
    assert moved.json()["parent_id"] is None

    assert admin.delete(f"/admin/categories/{furniture['id']}").status_code == 204
    assert "Furniture and fittings" not in by_name(admin)
    assert audit(db) == [
        "category.create",
        "category.create",
        "category.update",
        "category.update",
        "category.delete",
    ]


def test_a_patch_that_changes_nothing_is_not_audited(admin: TestClient, db: Session) -> None:
    dining = by_name(admin)["Dining"]
    response = admin.patch(f"/admin/categories/{dining['id']}", json={"name": "Dining"})
    assert response.status_code == 200
    assert audit(db) == []


def test_names_are_unique_among_siblings(admin: TestClient) -> None:
    cats = by_name(admin)
    duplicate = admin.post(
        "/admin/categories", json={"name": "dining", "default_purchase_nature": "dining"}
    )
    assert duplicate.status_code == 409
    rename = admin.patch(f"/admin/categories/{cats['Cash']['id']}", json={"name": "OTHER"})
    assert rename.status_code == 409
    # The same name under another parent is fine.
    elsewhere = admin.post(
        "/admin/categories",
        json={
            "parent_id": cats["Groceries"]["id"],
            "name": "Accessories",
            "default_purchase_nature": "consumable",
        },
    )
    assert elsewhere.status_code == 201


def test_a_category_with_sub_categories_cannot_be_removed(admin: TestClient) -> None:
    groceries = by_name(admin)["Groceries"]
    response = admin.delete(f"/admin/categories/{groceries['id']}")
    assert response.status_code == 409
    assert "Groceries" in by_name(admin)


def test_a_category_cannot_move_below_itself(admin: TestClient) -> None:
    cats = by_name(admin)
    electronics, laptop = cats["Electronics"], cats["Laptop"]
    for parent in (electronics["id"], laptop["id"]):
        response = admin.patch(f"/admin/categories/{electronics['id']}", json={"parent_id": parent})
        assert response.status_code == 400
    assert by_name(admin)["Electronics"]["parent_id"] is None


def test_bad_input_is_refused(admin: TestClient) -> None:
    missing = "00000000-0000-0000-0000-000000000000"
    unknown_parent = admin.post(
        "/admin/categories",
        json={"parent_id": missing, "name": "Pets", "default_purchase_nature": "consumable"},
    )
    assert unknown_parent.status_code == 400
    for body in (
        {"name": "   ", "default_purchase_nature": "consumable"},
        {"name": "Pets", "default_purchase_nature": "luxury"},
        {"name": "Pets"},
    ):
        assert admin.post("/admin/categories", json=body).status_code == 422
    assert admin.patch(f"/admin/categories/{missing}", json={"name": "x"}).status_code == 404
    assert admin.delete(f"/admin/categories/{missing}").status_code == 404


def test_a_user_session_reads_but_cannot_change_the_tree(
    seeded: None, people: tuple[User, User]
) -> None:
    """Row-level security: a session scoped to a user reads every row but changes none."""
    with user_session(people[1].id) as db:
        assert db.scalar(select(func.count()).select_from(Category)) == 24
        with pytest.raises(DBAPIError, match="row-level security"):
            db.execute(
                text("INSERT INTO categories (name, default_purchase_nature) VALUES ('x', 'fee')")
            )
        db.rollback()
        changed = db.execute(text("UPDATE categories SET name = name || '!'")).rowcount  # type: ignore[attr-defined]
        deleted = db.execute(text("DELETE FROM categories")).rowcount  # type: ignore[attr-defined]
        db.commit()
    assert (changed, deleted) == (0, 0)

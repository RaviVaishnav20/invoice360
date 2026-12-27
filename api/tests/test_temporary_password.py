"""A temporary password only lets its user choose a new one (S-34.27, architecture §13)."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.auth.temporary import CHOOSE_PASSWORD
from app.models import User, UserRole
from tests.helpers import PASSWORD, make_user, signed_in
from tests.test_view_as import OWN_ANSWER, PUBLIC, api_routes, concrete

ALLOWED = {("GET", "/auth/me"), ("POST", "/auth/password")}


@pytest.fixture
def client(db: Session) -> Iterator[TestClient]:
    """An admin, so an admin endpoint's own 403 can't be mistaken for this one."""
    user: User = make_user(db, email="new@example.com", name="New", role=UserRole.ADMIN)
    user.must_change_password = True
    db.commit()
    with signed_in(user.email) as c:
        yield c


@pytest.mark.parametrize(
    "route", sorted(api_routes() - ALLOWED - PUBLIC - OWN_ANSWER), ids=lambda r: f"{r[0]} {r[1]}"
)
def test_every_other_endpoint_is_refused(client: TestClient, route: tuple[str, str]) -> None:
    method, path = route
    response = client.request(method, concrete(path), json={})
    assert response.status_code == 403, (method, path, response.text)
    assert response.json() == {"detail": CHOOSE_PASSWORD}


def test_sharing_into_the_app_stores_nothing(client: TestClient) -> None:
    jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + bytes(64)
    response = client.post(
        "/share", files=[("files", ("a.jpg", jpeg, "image/jpeg"))], follow_redirects=False
    )
    assert response.headers["location"] == "/upload?shared=failed"


def test_choosing_a_password_opens_the_app(client: TestClient) -> None:
    assert client.get("/auth/me").json()["must_change_password"] is True
    assert client.get("/overview").status_code == 403
    body = {"current_password": PASSWORD, "new_password": "my own password"}
    assert client.post("/auth/password", json=body).status_code == 200
    assert client.get("/overview").status_code == 200


def test_signing_out_works(client: TestClient) -> None:
    assert client.post("/auth/logout").status_code == 204
    assert client.get("/auth/me").status_code == 401

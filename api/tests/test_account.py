"""A user's own profile and password (S-2.3)."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.auth.router import LOCKED, SAME_PASSWORD, WRONG_CURRENT_PASSWORD
from app.main import app
from app.models import User
from tests.helpers import PASSWORD, login, make_user, signed_in

NEW_PASSWORD = "a brand new password"  # noqa: S105 - test value


@pytest.fixture
def user(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def client(user: User) -> Iterator[TestClient]:
    with signed_in(user.email) as c:
        yield c


def change(client: TestClient, current: str = PASSWORD, new: str = NEW_PASSWORD):  # type: ignore[no-untyped-def]
    return client.post("/auth/password", json={"current_password": current, "new_password": new})


def test_update_profile(client: TestClient) -> None:
    response = client.patch(
        "/auth/me",
        json={"display_name": "  Asha K  ", "display_currency": "INR", "home_country": "IN"},
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["display_name"], body["display_currency"], body["home_country"]) == (
        "Asha K",
        "INR",
        "IN",
    )
    assert client.get("/auth/me").json()["display_name"] == "Asha K"


def test_partial_update_keeps_other_fields_and_null_clears_country(client: TestClient) -> None:
    client.patch("/auth/me", json={"home_country": "AE", "display_currency": "USD"})
    body = client.patch("/auth/me", json={"display_name": "Asha"}).json()
    assert (body["display_currency"], body["home_country"]) == ("USD", "AE")
    body = client.patch("/auth/me", json={"home_country": None}).json()
    assert body["home_country"] is None
    assert body["display_currency"] == "USD"


@pytest.mark.parametrize(
    "body",
    [
        {"display_currency": "XYZ"},
        {"display_currency": "aed"},
        {"home_country": "US"},
        {"display_name": ""},
        {"display_name": "   "},
        {"display_name": "x" * 201},
    ],
)
def test_invalid_profile_is_rejected(client: TestClient, body: dict[str, str]) -> None:
    assert client.patch("/auth/me", json=body).status_code == 422


def test_profile_cannot_change_role_or_email(client: TestClient) -> None:
    body = client.patch("/auth/me", json={"role": "admin", "email": "x@example.com"}).json()
    assert (body["role"], body["email"]) == ("user", "asha@example.com")


def test_signed_out_cannot_change_profile_or_password(clean_state: None) -> None:
    with TestClient(app) as anon:
        assert anon.patch("/auth/me", json={"display_name": "X"}).status_code == 401
        assert change(anon).status_code == 401


def test_change_password(client: TestClient, user: User) -> None:
    response = change(client)
    assert response.status_code == 200
    assert client.get("/auth/me").status_code == 200  # this session is kept
    with TestClient(app) as other:
        assert login(other, user.email).status_code == 401
        assert login(other, user.email, NEW_PASSWORD).status_code == 200


def test_change_password_ends_other_sessions(client: TestClient, user: User) -> None:
    with signed_in(user.email) as other:
        assert change(client).status_code == 200
        assert other.get("/auth/me").status_code == 401
    assert client.get("/auth/me").status_code == 200


def test_wrong_current_password(client: TestClient) -> None:
    response = change(client, current="wrong")
    assert response.status_code == 400
    assert response.json() == {"detail": WRONG_CURRENT_PASSWORD}


def test_new_password_rules(client: TestClient) -> None:
    assert change(client, new="short").status_code == 422
    response = change(client, new=PASSWORD)
    assert response.status_code == 400
    assert response.json() == {"detail": SAME_PASSWORD}


def test_guessing_the_current_password_locks(client: TestClient) -> None:
    for _ in range(5):
        assert change(client, current="wrong").status_code == 400
    response = change(client)
    assert response.status_code == 429
    assert response.json() == {"detail": LOCKED}


def test_guessing_the_current_password_locks_whatever_the_address(client: TestClient) -> None:
    body = {"current_password": "wrong", "new_password": NEW_PASSWORD}
    for n in range(5):
        headers = {"X-Forwarded-For": f"198.51.100.{n}"}
        assert client.post("/auth/password", json=body, headers=headers).status_code == 400
    assert change(client).status_code == 429


def test_failed_sign_ins_dont_stop_a_password_change(client: TestClient, user: User) -> None:
    with TestClient(app) as other:
        for _ in range(6):
            login(other, user.email, "wrong")
    assert change(client).status_code == 200

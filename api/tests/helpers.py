"""Helpers shared by API tests: users and signed-in clients."""

from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy.orm import Session

from app.auth.passwords import hash_password
from app.main import app
from app.models import User, UserRole, UserStatus

PASSWORD = "correct horse battery"  # noqa: S105 - test value


def make_user(
    db: Session,
    email: str = "asha@example.com",
    name: str = "Asha",
    role: UserRole = UserRole.USER,
    status: UserStatus = UserStatus.ACTIVE,
    password: str = PASSWORD,
) -> User:
    user = User(
        email=email,
        display_name=name,
        password_hash=hash_password(password),
        role=role,
        status=status,
    )
    db.add(user)
    db.commit()
    return user


def login(client: TestClient, email: str, password: str = PASSWORD) -> Response:
    return client.post("/auth/login", json={"email": email, "password": password})


def signed_in(email: str, password: str = PASSWORD) -> TestClient:
    """A new client (its own cookie jar) signed in as `email`. Close it after use."""
    client = TestClient(app)
    response = login(client, email, password)
    assert response.status_code == 200, response.text
    return client

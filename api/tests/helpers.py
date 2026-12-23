"""Helpers shared by API tests: users and signed-in clients."""

from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app.auth.passwords import hash_password
from app.config import APP_ADMIN_ROLE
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


# The one admin view that reads accounts, statements, transactions and payment links (S-29.4): the
# spend ledger's lines, with none of their columns (`tests/test_admin_statement_spend.py` pins its
# columns).
ADMIN_LEDGER = ["admin_spending_ledger"]


def admin_views_reading(engine: Engine, *tables: str) -> list[str]:
    """The views `app_admin` can read that read any of `tables` (architecture §13). A user's own
    views, like `spend_ledger` (S-29.1), may read them: the admin has no grant on those."""
    with engine.connect() as conn:
        found = conn.scalars(
            text(
                "SELECT DISTINCT view_name FROM information_schema.view_table_usage "
                "WHERE table_name = ANY(:tables) "
                "AND has_table_privilege(:role, quote_ident(view_name), 'SELECT')"
            ),
            {"tables": list(tables), "role": APP_ADMIN_ROLE},
        ).all()
    return sorted(found)


def admin_can_read(engine: Engine, relation: str) -> bool:
    with engine.connect() as conn:
        return bool(
            conn.scalar(
                text("SELECT has_table_privilege(:role, :relation, 'SELECT')"),
                {"role": APP_ADMIN_ROLE, "relation": relation},
            )
        )

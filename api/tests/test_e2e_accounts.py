"""The end-to-end test accounts stay out of real stacks (REVIEW H1).

`make e2e` seeds an admin and a user with a password it makes up for the run, in a Compose project
of its own (`infra/e2e.sh`), whose containers have `E2E_STACK=true`. Anywhere else the accounts
can't be seeded, can't sign in, and `make remove-e2e-users` deletes any an older `make e2e` left.
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import cli
from app.config import get_settings
from app.main import app
from app.models import User, UserRole, UserStatus
from tests.helpers import PASSWORD, login, make_user
from tests.test_spend_ledger import tree  # noqa: F401 - fixture

E2E_PASSWORD = "a long enough password"  # noqa: S105 - test value


def e2e_stack(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    monkeypatch.setenv("E2E_STACK", "true" if on else "false")
    get_settings.cache_clear()


@pytest.fixture
def client(clean_state: None) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def fresh_settings() -> Iterator[None]:
    yield
    get_settings.cache_clear()


def test_seeding_the_test_accounts_is_refused_outside_the_e2e_stack(
    db: Session, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    e2e_stack(monkeypatch, on=False)
    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, E2E_PASSWORD)

    assert cli.main(["seed-e2e"]) == 1

    assert "make e2e" in capsys.readouterr().err
    assert db.scalars(select(User.email)).all() == []


def test_the_test_accounts_sign_in_only_in_the_e2e_stack(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    for email, role in (
        ("e2e-admin@example.com", UserRole.ADMIN),
        ("e2e-user@example.com", UserRole.USER),
        ("e2e-temp-desktop-1@example.com", UserRole.USER),
    ):
        make_user(db, email=email, role=role)

    e2e_stack(monkeypatch, on=False)
    for email in (
        "e2e-admin@example.com",
        "E2E-User@example.com",
        "e2e-temp-desktop-1@example.com",
    ):
        assert login(client, email).status_code == 401

    e2e_stack(monkeypatch, on=True)
    assert login(client, "e2e-admin@example.com").status_code == 200


def test_other_example_accounts_still_sign_in(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_user(db, email="e2e@example.com")
    e2e_stack(monkeypatch, on=False)
    assert login(client, "e2e@example.com", PASSWORD).status_code == 200


def test_remove_e2e_users_deletes_the_test_accounts_and_nothing_else(
    db: Session,
    tree: None,  # noqa: F811 - the seed files its Overview filter rows under categories
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    e2e_stack(monkeypatch, on=True)
    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, E2E_PASSWORD)
    assert cli.main(["seed-e2e"]) == 0  # the accounts and their invoices and statements
    make_user(db, email="e2e-temp-phone-1@example.com", status=UserStatus.DISABLED)
    make_user(db, email="asha@example.com")
    e2e_stack(monkeypatch, on=False)

    assert cli.main(["remove-e2e-users"]) == 0

    assert "Removed 3 end-to-end test account(s)" in capsys.readouterr().out
    db.expire_all()
    assert db.scalars(select(User.email)).all() == ["asha@example.com"]
    assert cli.main(["remove-e2e-users"]) == 0  # nothing left
    assert "Removed 0" in capsys.readouterr().out


def test_a_test_accounts_session_ends_outside_the_e2e_stack(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_user(db, email="e2e-user@example.com")
    e2e_stack(monkeypatch, on=True)
    assert login(client, "e2e-user@example.com").status_code == 200
    assert client.get("/auth/me").status_code == 200

    e2e_stack(monkeypatch, on=False)  # the same session, kept by Redis, in a real stack

    assert client.get("/auth/me").status_code == 401

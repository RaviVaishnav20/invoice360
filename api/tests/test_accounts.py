"""Accounts and cards: adding, editing, archiving, last-4 checks, isolation, the admin (S-24.1)."""

import logging
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import Session

from app.accounts.service import FULL_NUMBER, LAST4_REQUIRED, NOT_LAST4, clean_last4
from app.config import APP_ADMIN_ROLE
from app.db import get_engine, user_session
from app.models import Account, AccountType, User, UserRole
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated

FULL_CARD = "4111 1111 1111 4821"
ENBD_VISA = {
    "bank": "Emirates NBD",
    "country": "AE",
    "type": "credit_card",
    "last4": "4821",
    "currency": "AED",
    "nickname": "ENBD Visa",
    "card_member": "Asha K",
}
HDFC_SAVINGS = {
    "bank": "HDFC Bank",
    "country": "IN",
    "type": "savings",
    "last4": "7788",
    "currency": "INR",
    "nickname": "HDFC Savings",
}


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db, email="asha@example.com", name="Asha")


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


@pytest.fixture
def admin(db: Session) -> User:
    return make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


@pytest.fixture
def ben_client(ben: User) -> Iterator[TestClient]:
    with signed_in(ben.email) as client:
        yield client


@pytest.fixture
def admin_client(admin: User) -> Iterator[TestClient]:
    with signed_in(admin.email) as client:
        yield client


def add(client: TestClient, **body: Any) -> dict[str, Any]:
    response = client.post("/accounts", json=body)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


def stored_last4(user_id: uuid.UUID) -> list[str | None]:
    with user_session(user_id) as session:
        return list(session.scalars(select(Account.last4)))


# --- Row-level security and the admin ---


def _make_account(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    row = Account(
        user_id=user_id, bank="FAB", country="AE", type="savings", last4="1234", currency="AED"
    )
    db.add(row)
    db.flush()
    return row.id


def test_accounts_are_isolated(clean_state: None) -> None:
    assert_isolated("accounts", _make_account)


def test_app_admin_has_no_access(asha: User) -> None:
    with user_session(asha.id) as session:
        _make_account(session, asha.id)
        session.commit()
    for statement in (
        "SELECT 1 FROM accounts",
        "UPDATE accounts SET nickname = 'x'",
        "DELETE FROM accounts",
    ):
        with get_engine().connect() as conn, conn.begin():
            conn.execute(text(f"SET LOCAL ROLE {APP_ADMIN_ROLE}"))
            with pytest.raises(ProgrammingError, match="permission denied"):
                conn.execute(text(statement))


def test_no_admin_view_shows_accounts(owner_engine: Any) -> None:
    with owner_engine.connect() as conn:
        views = conn.scalars(
            text(
                "SELECT DISTINCT view_name FROM information_schema.view_table_usage "
                "WHERE table_name = 'accounts'"
            )
        ).all()
    assert views == []


def test_the_acceptance_example(
    asha: User, asha_client: TestClient, ben_client: TestClient, admin_client: TestClient
) -> None:
    add(asha_client, **ENBD_VISA)
    add(asha_client, **HDFC_SAVINGS)

    mine = asha_client.get("/accounts").json()
    assert [(a["nickname"], a["last4"], a["currency"]) for a in mine] == [
        ("ENBD Visa", "4821", "AED"),
        ("HDFC Savings", "7788", "INR"),
    ]
    assert ben_client.get("/accounts").json() == []
    # The admin's own list is empty, and while viewing as Asha the endpoint refuses.
    assert admin_client.get("/accounts").json() == []
    started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert started.status_code == 200, started.text
    viewing = admin_client.get("/accounts")
    assert viewing.status_code == 403
    assert "4821" not in viewing.text
    edit = admin_client.put(f"/accounts/{mine[0]['id']}", json=ENBD_VISA)
    assert edit.status_code == 403


def test_another_users_account_cant_be_edited(
    asha_client: TestClient, ben_client: TestClient
) -> None:
    visa = add(asha_client, **ENBD_VISA)
    response = ben_client.put(f"/accounts/{visa['id']}", json={**ENBD_VISA, "nickname": "Mine"})
    assert response.status_code == 404
    assert asha_client.get("/accounts").json()[0]["nickname"] == "ENBD Visa"


# --- Last 4 digits ---


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("4821", "4821"),
        (" 4821 ", "4821"),
        ("••4821", "4821"),
        ("**** 4821", "4821"),
        ("x4821", "4821"),
    ],
)
def test_last4_accepts_four_digits(value: str, expected: str) -> None:
    assert clean_last4(value, AccountType.CREDIT_CARD) == expected


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (FULL_CARD, FULL_NUMBER),
        ("4111111111114821", FULL_NUMBER),
        ("12345", FULL_NUMBER),
        ("482", NOT_LAST4),
        ("48a1", NOT_LAST4),
        ("48 21", NOT_LAST4),
        ("", LAST4_REQUIRED),
        (None, LAST4_REQUIRED),
    ],
)
def test_last4_refuses_anything_else(value: str | None, message: str) -> None:
    with pytest.raises(Exception, match=message.replace(".", r"\.")):
        clean_last4(value, AccountType.SAVINGS)


def test_a_wallet_may_have_no_number() -> None:
    assert clean_last4("", AccountType.WALLET) is None
    assert clean_last4(None, AccountType.WALLET) is None


def test_a_full_number_is_refused_and_never_repeated_or_logged(
    asha: User, asha_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    response = asha_client.post("/accounts", json={**ENBD_VISA, "last4": FULL_CARD})
    assert response.status_code == 400
    assert response.json() == {"detail": FULL_NUMBER}
    # A request that also fails validation (no bank) doesn't echo the number either.
    broken = asha_client.post("/accounts", json={**ENBD_VISA, "bank": None, "last4": FULL_CARD})
    assert broken.status_code == 422
    too_long = asha_client.post("/accounts", json={**ENBD_VISA, "last4": "4" * 80})
    assert too_long.status_code == 422
    for body in (response.text, broken.text, too_long.text, caplog.text):
        assert "1111" not in body
        assert "4444" not in body
    assert stored_last4(asha.id) == []


@pytest.mark.parametrize("last4", ["41111111", "48a1", "482"])
def test_the_database_refuses_anything_but_four_digits(asha: User, last4: str) -> None:
    with user_session(asha.id) as session:
        session.add(
            Account(
                user_id=asha.id,
                bank="FAB",
                country="AE",
                type="credit_card",
                last4=last4,
                currency="AED",
            )
        )
        with pytest.raises(DBAPIError):
            session.commit()


def test_editing_checks_the_number_too(asha_client: TestClient) -> None:
    visa = add(asha_client, **ENBD_VISA)
    response = asha_client.put(f"/accounts/{visa['id']}", json={**ENBD_VISA, "last4": FULL_CARD})
    assert response.status_code == 400
    assert response.json() == {"detail": FULL_NUMBER}
    assert asha_client.get("/accounts").json()[0]["last4"] == "4821"


# --- Adding, editing, archiving ---


def test_adding_cleans_the_fields(asha_client: TestClient) -> None:
    made = add(
        asha_client,
        bank="  Emirates   NBD ",
        country="AE",
        type="savings",
        last4="••0042",
        currency="AED",
        nickname="  ",
        card_member="Asha K",  # not a card: dropped
    )
    assert made["bank"] == "Emirates NBD"
    assert made["last4"] == "0042"
    assert made["nickname"] is None
    assert made["card_member"] is None
    assert made["status"] == "active"
    assert made["type_key"] is None


def test_a_wallet_without_a_number(asha_client: TestClient) -> None:
    made = add(asha_client, bank="Careem Pay", country="AE", type="wallet", currency="AED")
    assert made["last4"] is None
    response = asha_client.post(
        "/accounts", json={"bank": "FAB", "country": "AE", "type": "savings", "currency": "AED"}
    )
    assert response.status_code == 400
    assert response.json() == {"detail": LAST4_REQUIRED}


def test_the_same_account_cant_be_added_twice(asha_client: TestClient) -> None:
    add(asha_client, **ENBD_VISA)
    again = asha_client.post("/accounts", json={**ENBD_VISA, "bank": "emirates nbd"})
    assert again.status_code == 400
    assert "already have" in again.json()["detail"]
    # Another type or number is another account.
    add(asha_client, **{**ENBD_VISA, "type": "debit_card"})
    add(asha_client, **{**ENBD_VISA, "last4": "4822"})


def test_choices_are_limited(asha_client: TestClient) -> None:
    for change in ({"country": "US"}, {"currency": "JPY"}, {"type": "loan"}, {"bank": " "}):
        response = asha_client.post("/accounts", json={**ENBD_VISA, **change})
        assert response.status_code == 422, change


def test_edit_archive_and_restore(asha_client: TestClient) -> None:
    hdfc = add(asha_client, **HDFC_SAVINGS)
    visa = add(asha_client, **ENBD_VISA)

    edited = asha_client.put(
        f"/accounts/{visa['id']}", json={**ENBD_VISA, "nickname": "Travel card", "last4": "4822"}
    )
    assert edited.status_code == 200, edited.text
    assert (edited.json()["nickname"], edited.json()["last4"]) == ("Travel card", "4822")

    archived = asha_client.put(
        f"/accounts/{visa['id']}", json={**ENBD_VISA, "last4": "4822", "status": "archived"}
    )
    assert archived.json()["status"] == "archived"
    # Archived ones come last, and stay listed so they can be restored.
    listed = asha_client.get("/accounts").json()
    assert [a["id"] for a in listed] == [hdfc["id"], visa["id"]]

    restored = asha_client.put(f"/accounts/{visa['id']}", json={**ENBD_VISA, "last4": "4822"})
    assert restored.json()["status"] == "active"


def test_editing_into_a_duplicate_is_refused(asha_client: TestClient) -> None:
    add(asha_client, **ENBD_VISA)
    other = add(asha_client, **{**ENBD_VISA, "last4": "4822"})
    response = asha_client.put(f"/accounts/{other['id']}", json=ENBD_VISA)
    assert response.status_code == 400
    assert "already have" in response.json()["detail"]


def test_changing_the_type_clears_the_statement_type(asha: User, asha_client: TestClient) -> None:
    visa = add(asha_client, **ENBD_VISA)
    with user_session(asha.id) as session:
        row = session.get(Account, uuid.UUID(visa["id"]))
        assert row is not None
        row.type_key = "generic.ae.credit_card"
        session.commit()
    same = asha_client.put(f"/accounts/{visa['id']}", json={**ENBD_VISA, "nickname": "x"})
    assert same.json()["type_key"] == "generic.ae.credit_card"
    changed = asha_client.put(f"/accounts/{visa['id']}", json={**ENBD_VISA, "type": "debit_card"})
    assert changed.json()["type_key"] is None


def test_unknown_account_is_404(asha_client: TestClient) -> None:
    response = asha_client.put(f"/accounts/{uuid.uuid4()}", json=ENBD_VISA)
    assert response.status_code == 404

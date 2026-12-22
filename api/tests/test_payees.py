"""Payees (S-27.3, architecture §10.1): Settings → Payees.

How a pattern finds rows (a VPA, or words of a name), then the API: add, edit, delete, refuse a
duplicate, and the acceptance criteria: money sent to others counts under "Transfers to others",
and switching a payee off leaves it out (and back on counts it again). Payees are isolated per
user, and an admin viewing as a user can't read them.

No test calls an AI service.
"""

import uuid
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.db import user_session
from app.models import Payee, Transaction, User, UserRole
from app.registry.admin import system_session
from app.statements import spend
from app.statements.payees import matches, pattern_of, payee_of
from app.statements.transfers import refresh_pairs
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.test_categories import load_migration
from tests.test_transfers import DEBIT, NOV, Book, state


@pytest.fixture
def tree(db: Session) -> None:
    with system_session() as system:
        load_migration().seed(system.connection())
        system.commit()


@pytest.fixture
def asha(db: Session, tree: None) -> User:
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def ben(db: Session, tree: None) -> User:
    return make_user(db, email="ben@example.com", name="Ben Thomas")


def row(description: str, merchant: str | None = None, vpa: str | None = None) -> Transaction:
    return Transaction(
        description_raw=description,
        merchant=merchant,
        upi_vpa=vpa,
        amount=Decimal("1.00"),
        direction=DEBIT,
    )


def test_patterns() -> None:
    assert pattern_of("  Rahul   Kumar ") == "rahul kumar"
    assert pattern_of("Rahul.K@OkHDFC") == "rahul.k@okhdfc"
    assert pattern_of("!!!") == ""

    upi = row("UPI/1234/RAHUL KUMAR/rahul.k@okhdfc", merchant="Rahul Kumar", vpa="rahul.k@okhdfc")
    assert matches(upi, "rahul.k@okhdfc")
    assert matches(upi, "rahul kumar")
    assert matches(row("IMPS TO RAHUL KUMAR SHARMA"), "kumar sharma")
    assert not matches(row("IMPS TO RAHULKUMAR"), "rahul kumar")  # whole words only
    assert not matches(row("IMPS TO KUMAR RAHUL"), "rahul kumar")  # in order
    assert not matches(upi, "rahul@okhdfc")

    by_name = Payee(name="Rahul", pattern="rahul kumar", kind="friend", counts_as_spend=True)
    by_vpa = Payee(name="Rahul", pattern="rahul.k@okhdfc", kind="family", counts_as_spend=False)
    assert payee_of(upi, [by_name, by_vpa]) is by_vpa  # a VPA wins
    assert payee_of(row("POS CARREFOUR"), [by_name, by_vpa]) is None


def sent_to(user_id: uuid.UUID, txn_id: uuid.UUID) -> None:
    """Type a row as money sent to others, as the AI would."""
    with user_session(user_id) as db:
        target = db.get_one(Transaction, txn_id)
        target.txn_type, target.txn_type_source = "sent_to_others", "ai"
        db.flush()
        spend.apply(db, user_id, [target])
        refresh_pairs(db, user_id)
        db.commit()


def test_switching_a_payee_off_leaves_their_transfers_out(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    (sent,) = book.statement(current, [("IMPS TO RAHUL KUMAR", "700.00", DEBIT, NOV)])
    sent_to(asha.id, sent)
    assert state(asha.id, sent)[3:] == ("spend", None)

    with signed_in("asha@example.com") as client:
        response = client.post("/payees", json={"name": "Rahul Kumar", "kind": "family"})
        assert response.status_code == 201, response.text
        payee = response.json()
        assert (payee["pattern"], payee["kind"], payee["counts_as_spend"]) == (
            "rahul kumar",
            "family",
            True,
        )
        assert state(asha.id, sent)[3:] == ("spend", None)

        off = {
            "name": "Rahul",
            "pattern": "rahul kumar",
            "kind": "family",
            "counts_as_spend": False,
        }
        response = client.put(f"/payees/{payee['id']}", json=off)
        assert response.status_code == 200, response.text
        assert response.json()["name"] == "Rahul"
        assert state(asha.id, sent)[3:] == ("excluded", "payee")

        assert client.get("/payees").json() == [response.json()]

        assert client.delete(f"/payees/{payee['id']}").status_code == 204
        assert state(asha.id, sent)[3:] == ("spend", None)
        assert client.get("/payees").json() == []


def test_own_payees_dont_count_by_default_and_duplicates_are_refused(asha: User) -> None:
    with signed_in("asha@example.com") as client:
        response = client.post("/payees", json={"name": "Asha HDFC", "kind": "own"})
        assert response.status_code == 201, response.text
        assert response.json()["counts_as_spend"] is False
        again = client.post(
            "/payees", json={"name": "Asha", "pattern": "ASHA  HDFC", "kind": "friend"}
        )
        assert again.status_code == 400
        assert again.json()["detail"] == "You already have a payee with this name or pattern."
        blank = client.post("/payees", json={"name": "!!!", "kind": "friend"})
        assert blank.status_code == 400
        missing = client.put(f"/payees/{uuid.uuid4()}", json={"name": "X", "kind": "friend"})
        assert missing.status_code == 404


def test_another_users_payee_is_not_found(asha: User, ben: User) -> None:
    with signed_in("asha@example.com") as client:
        payee = client.post("/payees", json={"name": "Rahul Kumar", "kind": "friend"}).json()
    with signed_in("ben@example.com") as client:
        assert client.get("/payees").json() == []
        assert client.delete(f"/payees/{payee['id']}").status_code == 404
        edit = client.put(f"/payees/{payee['id']}", json={"name": "Mine", "kind": "friend"})
        assert edit.status_code == 404


def test_an_admin_viewing_as_a_user_cant_read_payees(db: Session, asha: User) -> None:
    make_user(db, email="admin@example.com", name="Admin", role=UserRole.ADMIN)
    with signed_in("admin@example.com") as client:
        started = client.post("/admin/view-as", json={"user_id": str(asha.id)})
        assert started.status_code in (200, 201, 204), started.text
        assert client.get("/payees").status_code == 403


def test_payees_are_isolated(asha: User) -> None:
    def make_payee(db: Session, user_id: uuid.UUID) -> uuid.UUID:
        payee = Payee(
            user_id=user_id,
            name="Rahul",
            pattern=f"rahul {uuid.uuid4().hex[:6]}",
            kind="friend",
            counts_as_spend=True,
        )
        db.add(payee)
        db.flush()
        return payee.id

    assert_isolated("payees", make_payee)

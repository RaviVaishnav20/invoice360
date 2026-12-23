"""Split payments and manual linking (S-28.2, architecture §10.4).

The acceptance example first: one AED 450 charge paying two Amazon invoices (300 + 150), linked
by hand with the right allocations. Then the totals rule (never more than the transaction or the
invoice), one invoice paid two ways, another currency, accepting, rejecting and unlinking (and
that the engine respects them when it runs again), the "Link manually" search, the statement's
row flag, and who can see what: another user and the admin's "view as" get nothing.

No test calls an AI service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db import user_session
from app.matching.engine import link_transactions
from app.models import PaymentLink, Transaction, User, UserRole
from app.models.payment_link import LinkStatus
from tests.helpers import make_user, signed_in
from tests.test_matching import CREDIT, DEBIT, NOV, bill, card, links
from tests.test_matching import tree as tree  # the category tree fixture
from tests.test_transfers import Book

AUTO, SUGGESTED = LinkStatus.AUTO.value, LinkStatus.SUGGESTED.value
USER, REJECTED = LinkStatus.USER.value, LinkStatus.REJECTED.value


@pytest.fixture
def asha(db: Session, tree: None) -> User:
    return make_user(db, email="asha@example.com", name="Asha Menon")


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


def link(client: TestClient, invoice: uuid.UUID, txn: uuid.UUID, **body: Any) -> Any:
    return client.post(
        "/payment-links", json={"invoice_id": str(invoice), "txn_id": str(txn), **body}
    )


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json() if status != 204 else None


def amazon_split(asha: User) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """One AED 450 card charge and two Amazon invoices of the same day, 300 and 150."""
    (charge,) = card(Book(asha.id), [("AMAZON.AE MKTPLACE DUBAI AE", "450.00", DEBIT, NOV)])
    first = bill(asha.id, "Amazon", "300.00")
    second = bill(asha.id, "Amazon", "150.00")
    return charge, first, second


# --- The acceptance example ---


def test_one_charge_pays_two_invoices_with_the_right_allocations(
    asha: User, asha_client: TestClient
) -> None:
    charge, first, second = amazon_split(asha)
    assert links(asha.id) == {}  # no amount matches: the engine links nothing

    found = ok(asha_client.get("/payment-links/candidates", params={"txn_id": str(charge)}))
    assert {c["invoice"]["id"] for c in found["invoices"]} == {str(first), str(second)}

    one = ok(link(asha_client, first, charge), 201)
    assert (one["status"], one["allocated_amount"], one["currency"]) == (USER, "300.00", "AED")
    two = ok(link(asha_client, second, charge), 201)
    assert two["allocated_amount"] == "150.00"  # what was left on the charge

    payments = ok(asha_client.get(f"/transactions/{charge}/payments"))
    assert payments["txn"]["remaining"] == "0.00"
    assert sorted(k["allocated_amount"] for k in payments["links"]) == ["150.00", "300.00"]
    for invoice in (first, second):
        paid = ok(asha_client.get(f"/invoices/{invoice}/payments"))
        assert paid["invoice"]["remaining"] == "0.00"
        assert [k["txn"]["id"] for k in paid["links"]] == [str(charge)]
        assert paid["links"][0]["txn"]["account"] == "Emirates NBD credit card ••4821"

    # The charge is spent: a third invoice can't take any of it, and the engine leaves it alone.
    third = bill(asha.id, "Amazon", "450.00")
    response = link(asha_client, third, charge)
    assert response.status_code == 409
    assert "already fully linked" in response.json()["detail"]
    assert links(asha.id) == {(first, charge): USER, (second, charge): USER}


# --- The totals ---


def test_links_never_add_up_to_more_than_the_transaction_or_the_invoice(
    asha: User, asha_client: TestClient
) -> None:
    charge, first, second = amazon_split(asha)
    over_invoice = link(asha_client, first, charge, allocated_amount="310.00")
    assert over_invoice.status_code == 409
    assert "more than the invoice (AED 300.00)" in over_invoice.json()["detail"]

    one = ok(link(asha_client, first, charge, allocated_amount="200.00"), 201)
    two = ok(link(asha_client, second, charge), 201)
    assert two["allocated_amount"] == "150.00"  # the invoice's, not the 250 left on the charge

    over_txn = asha_client.patch(f"/payment-links/{one['id']}", json={"allocated_amount": "301"})
    assert over_txn.status_code == 409
    assert "more than the transaction (AED 450.00)" in over_txn.json()["detail"]
    changed = ok(asha_client.patch(f"/payment-links/{one['id']}", json={"allocated_amount": "300"}))
    assert changed["allocated_amount"] == "300.00"

    for bad in ("0", "-5", "1.234"):
        response = asha_client.patch(f"/payment-links/{one['id']}", json={"allocated_amount": bad})
        assert response.status_code == 422


def test_one_invoice_paid_two_ways(asha: User, asha_client: TestClient) -> None:
    book = Book(asha.id)
    (gift,) = book.statement(
        book.account("savings", "1234"), [("NOON GIFT CARD", Decimal("200.00"), DEBIT, NOV)]
    )
    (rest,) = card(book, [("NOON.COM DUBAI AE", "300.00", DEBIT, NOV)])
    tv = bill(asha.id, "Noon", "500.00")

    assert ok(link(asha_client, tv, gift), 201)["allocated_amount"] == "200.00"
    assert ok(link(asha_client, tv, rest), 201)["allocated_amount"] == "300.00"

    paid = ok(asha_client.get(f"/invoices/{tv}/payments"))
    assert paid["invoice"]["remaining"] == "0.00"
    assert len(paid["links"]) == 2


def test_another_currency_takes_the_whole_charge_within_the_fx_tolerance(
    asha: User, asha_client: TestClient
) -> None:
    # USD 11.99 at the invoice's rate is AED 44.03; the card charged 45.60 (a 3.6% markup).
    (charge,) = card(Book(asha.id), [("SOME SAAS SAN FRANCISCO US", "45.60", DEBIT, NOV)])
    plan = bill(asha.id, "Other SaaS", "11.99", currency="USD", total_aed="44.03")
    made = ok(link(asha_client, plan, charge), 201)
    assert made["allocated_amount"] == "45.60"
    assert ok(asha_client.get(f"/transactions/{charge}/payments"))["txn"]["remaining"] == "0.00"


def test_rows_and_invoices_that_cant_be_linked(asha: User, asha_client: TestClient) -> None:
    refund, charge = card(
        Book(asha.id),
        [("AMAZON.AE REFUND", "50.00", CREDIT, NOV), ("AMAZON.AE", "50.00", DEBIT, NOV)],
    )
    order = bill(asha.id, "Amazon", "50.00", match=False)
    response = link(asha_client, order, refund)
    assert response.status_code == 409
    assert response.json()["detail"] == "Only a payment out can be linked to an invoice."
    assert not ok(asha_client.get(f"/transactions/{refund}/payments"))["payable"]

    credit_note = bill(asha.id, "Amazon", "50.00", doc_kind="refund", match=False)
    assert link(asha_client, credit_note, charge).status_code == 409
    assert link(asha_client, uuid.uuid4(), charge).status_code == 404


# --- Accept, reject, unlink ---


def test_accepting_a_suggestion_drops_the_others_of_the_charge(
    asha: User, asha_client: TestClient
) -> None:
    (charge,) = card(Book(asha.id), [("STARBUCKS COFFEE DUBAI AE", "32.00", DEBIT, NOV)])
    first = bill(asha.id, "Starbucks", "32.00")
    second = bill(asha.id, "Starbucks", "32.00")
    payments = ok(asha_client.get(f"/transactions/{charge}/payments"))
    assert payments["links"] == []
    assert {s["invoice"]["id"] for s in payments["suggestions"]} == {str(first), str(second)}

    accepted = ok(link(asha_client, second, charge), 201)
    assert (accepted["status"], accepted["allocated_amount"]) == (USER, "32.00")
    assert Decimal(accepted["score"]) >= Decimal("0.9")  # the suggestion's own score
    assert links(asha.id) == {(second, charge): USER}

    link_transactions(asha.id)  # the engine running again changes nothing
    assert links(asha.id) == {(second, charge): USER}


def test_a_rejected_suggestion_never_comes_back(asha: User, asha_client: TestClient) -> None:
    (charge,) = card(Book(asha.id), [("STARBUCKS COFFEE DUBAI AE", "32.00", DEBIT, NOV)])
    first = bill(asha.id, "Starbucks", "32.00")
    second = bill(asha.id, "Starbucks", "32.00")
    wrong = next(s for s in ok(asha_client.get(f"/invoices/{first}/payments"))["suggestions"])
    ok(asha_client.delete(f"/payment-links/{wrong['id']}"), 204)

    # With one of the two out, the other is the charge's only match: the engine links it.
    assert links(asha.id) == {(first, charge): REJECTED, (second, charge): AUTO}
    link_transactions(asha.id)
    assert links(asha.id) == {(first, charge): REJECTED, (second, charge): AUTO}
    assert ok(asha_client.get(f"/invoices/{first}/payments"))["suggestions"] == []


def test_unlinking_an_automatic_link_sticks_and_linking_by_hand_undoes_it(
    asha: User, asha_client: TestClient
) -> None:
    (charge,) = card(Book(asha.id), [("EXAMPLE GRILL DUBAI AE", "173.25", DEBIT, NOV)])
    grill = bill(asha.id, "Example Grill", "173.25")
    (auto,) = ok(asha_client.get(f"/invoices/{grill}/payments"))["links"]
    assert auto["status"] == AUTO

    ok(asha_client.delete(f"/payment-links/{auto['id']}"), 204)
    ok(asha_client.delete(f"/payment-links/{auto['id']}"), 204)  # twice is fine
    link_transactions(asha.id)
    assert links(asha.id) == {(grill, charge): REJECTED}
    assert ok(asha_client.get(f"/invoices/{grill}/payments"))["links"] == []

    again = ok(link(asha_client, grill, charge), 201)
    assert (again["id"], again["status"], again["allocated_amount"]) == (
        auto["id"],
        USER,
        "173.25",
    )
    assert link(asha_client, grill, charge).status_code == 409  # already linked


def test_changing_an_automatic_links_amount_makes_it_the_users(
    asha: User, asha_client: TestClient
) -> None:
    (charge,) = card(Book(asha.id), [("EXAMPLE GRILL DUBAI AE", "173.25", DEBIT, NOV)])
    grill = bill(asha.id, "Example Grill", "173.25")
    (auto,) = ok(asha_client.get(f"/transactions/{charge}/payments"))["links"]
    changed = ok(
        asha_client.patch(f"/payment-links/{auto['id']}", json={"allocated_amount": "100.00"})
    )
    assert (changed["status"], changed["allocated_amount"]) == (USER, "100.00")
    link_transactions(asha.id)
    with user_session(asha.id) as db:
        stored = db.scalars(select(PaymentLink)).one()
        assert (stored.invoice_id, stored.status, stored.allocated_amount) == (
            grill,
            USER,
            Decimal("100.00"),
        )


# --- The search ---


def test_the_manual_search_by_text_amount_and_date(asha: User, asha_client: TestClient) -> None:
    near, far = card(
        Book(asha.id),
        [
            ("CARREFOUR MOE DUBAI AE", "87.40", DEBIT, NOV + dt.timedelta(days=2)),
            ("CARREFOUR MOE DUBAI AE", "61.10", DEBIT, NOV + dt.timedelta(days=120)),
        ],
    )
    groceries = bill(asha.id, "Lulu", "99.00", match=False)

    def search(**params: str) -> list[str]:
        found = ok(
            asha_client.get(
                "/payment-links/candidates", params={"invoice_id": str(groceries), **params}
            )
        )
        return [c["txn"]["id"] for c in found["transactions"]]

    assert search() == [str(near)]  # without text: only the ones dated near the invoice
    assert search(q="carrefour") == [str(near), str(far)]
    assert search(q="61.10") == [str(far)]
    assert search(q="100%_") == []  # wildcards are plain text

    bad = asha_client.get("/payment-links/candidates")
    assert bad.status_code == 400
    both = asha_client.get(
        "/payment-links/candidates", params={"invoice_id": str(groceries), "txn_id": str(near)}
    )
    assert both.status_code == 400


def test_the_statement_flags_linked_and_suggested_rows(asha: User, asha_client: TestClient) -> None:
    linked, suggested, plain = card(
        Book(asha.id),
        [
            ("EXAMPLE GRILL DUBAI AE", "173.25", DEBIT, NOV),
            ("STARBUCKS COFFEE DUBAI AE", "32.00", DEBIT, NOV),
            ("ENOC 1043 AL BARSHA DUBAI AE", "120.00", DEBIT, NOV),
        ],
    )
    bill(asha.id, "Example Grill", "173.25")
    bill(asha.id, "Starbucks", "32.00")
    bill(asha.id, "Starbucks", "32.00")
    with user_session(asha.id) as db:
        statement_id = db.get_one(Transaction, linked).statement_id
    rows = ok(asha_client.get(f"/statements/{statement_id}"))["transactions"]
    assert {r["id"]: r["payment"] for r in rows} == {
        str(linked): "linked",
        str(suggested): "suggested",
        str(plain): None,
    }


# --- Who can see what ---


def test_another_user_and_the_admin_viewing_as_get_nothing(
    asha: User, asha_client: TestClient, ben_client: TestClient, admin_client: TestClient
) -> None:
    charge, first, _ = amazon_split(asha)
    made = ok(link(asha_client, first, charge), 201)

    assert ben_client.get(f"/invoices/{first}/payments").status_code == 404
    assert ben_client.get(f"/transactions/{charge}/payments").status_code == 404
    assert ben_client.delete(f"/payment-links/{made['id']}").status_code == 404
    patch = ben_client.patch(f"/payment-links/{made['id']}", json={"allocated_amount": "1"})
    assert patch.status_code == 404
    assert link(ben_client, first, charge).status_code == 404
    found = ben_client.get("/payment-links/candidates", params={"txn_id": str(charge)})
    assert found.status_code == 404
    assert links(asha.id) == {(first, charge): USER}

    ok(admin_client.post("/admin/view-as", json={"user_id": str(asha.id)}))
    for path in (
        f"/invoices/{first}/payments",
        f"/transactions/{charge}/payments",
        f"/payment-links/candidates?txn_id={charge}",
    ):
        response = admin_client.get(path)
        assert response.status_code == 403
        assert "450" not in response.text
    assert admin_client.delete(f"/payment-links/{made['id']}").status_code == 403
    assert link(admin_client, first, charge).status_code == 403


def test_the_database_allows_only_the_known_statuses(asha: User) -> None:
    charge, first, _ = amazon_split(asha)
    with user_session(asha.id) as db:
        db.add(
            PaymentLink(
                user_id=asha.id,
                invoice_id=first,
                txn_id=charge,
                allocated_amount=Decimal("300.00"),
                score=Decimal(0),
                status=REJECTED,
            )
        )
        db.commit()
        with pytest.raises(Exception, match="ck_payment_links_status"):
            db.execute(update(PaymentLink).values(status="maybe"))
            db.flush()
        db.rollback()
    assert links(asha.id) == {(first, charge): REJECTED}

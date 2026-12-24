"""A bill paid more than `MATCH_MAX_DAYS` after its date (REVIEW.md H5).

A DEWA bill dated 1 December and paid by card on 12 December used to have no link and no
suggestion, so both counted: AED 1,280 for a AED 640 bill. Now a charge of exactly the bill's
amount that names its merchant, up to `MATCH_SUGGEST_MAX_DAYS` (45) after it, is suggested,
never linked by itself. Until the user decides, the Overview says it may be counted twice.

No test calls an AI service.
"""

import datetime as dt
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import User
from tests.helpers import make_user, signed_in
from tests.test_matching import DEBIT, SUGGESTED, bill, links, tree  # noqa: F401 - fixture
from tests.test_refund_matching import card_statement, spend_total

BILL_DAY = dt.date(2026, 12, 1)
PAID = dt.date(2026, 12, 12)


@pytest.fixture
def asha(db: Session, tree: None) -> User:  # noqa: F811
    return make_user(db, email="asha@example.com", name="Asha Menon")


def overview_alerts(user: User) -> dict[str, Any]:
    with signed_in(user.email) as client:
        response = client.get("/overview", params={"date_from": "2026-01-01"})
    assert response.status_code == 200, response.text
    alerts: dict[str, Any] = response.json()["alerts"]
    return alerts


def test_a_bill_paid_11_days_later_is_suggested_and_flagged(asha: User) -> None:
    dewa = bill(asha.id, "DEWA", "640.00", BILL_DAY)
    (charge,) = card_statement(asha.id, [("DEWA DUBAI AE", "640.00", DEBIT, PAID)])

    assert links(asha.id) == {(dewa, charge): SUGGESTED}
    assert spend_total(asha.id) == 1280  # both count until the user decides
    assert overview_alerts(asha)["possible_double_counts"] == 1


def test_accepting_the_suggestion_counts_it_once(asha: User) -> None:
    dewa = bill(asha.id, "DEWA", "640.00", BILL_DAY)
    (charge,) = card_statement(asha.id, [("DEWA DUBAI AE", "640.00", DEBIT, PAID)])

    client: TestClient
    with signed_in(asha.email) as client:
        body = {"invoice_id": str(dewa), "txn_id": str(charge)}
        assert client.post("/payment-links", json=body).status_code == 201

    assert spend_total(asha.id) == 640
    assert overview_alerts(asha)["possible_double_counts"] == 0


def test_rejecting_it_clears_the_flag(asha: User) -> None:
    bill(asha.id, "DEWA", "640.00", BILL_DAY)
    card_statement(asha.id, [("DEWA DUBAI AE", "640.00", DEBIT, PAID)])
    with signed_in(asha.email) as client:
        [suggestion] = client.get(f"/invoices/{next(iter(links(asha.id)))[0]}/payments").json()[
            "suggestions"
        ]
        assert client.delete(f"/payment-links/{suggestion['id']}").status_code == 204
    assert overview_alerts(asha)["possible_double_counts"] == 0


def test_a_late_match_is_never_linked_by_itself_even_with_the_card(asha: User) -> None:
    dewa = bill(asha.id, "DEWA", "640.00", BILL_DAY, card_last4="4821")
    (charge,) = card_statement(asha.id, [("DEWA DUBAI AE", "640.00", DEBIT, PAID)])
    assert links(asha.id) == {(dewa, charge): SUGGESTED}


@pytest.mark.parametrize(
    ("description", "amount", "day"),
    [
        ("DEWA DUBAI AE", "640.00", BILL_DAY + dt.timedelta(days=46)),  # too late
        ("DEWA DUBAI AE", "645.00", PAID),  # another amount
        ("CARREFOUR MOE", "640.00", PAID),  # another merchant
        ("DEWA DUBAI AE", "640.00", BILL_DAY - dt.timedelta(days=1)),  # before the bill
    ],
)
def test_a_late_charge_must_be_the_exact_amount_at_the_same_merchant(
    asha: User, description: str, amount: str, day: dt.date
) -> None:
    bill(asha.id, "DEWA", "640.00", BILL_DAY)
    card_statement(asha.id, [(description, amount, DEBIT, day)])
    assert links(asha.id) == {}
    assert overview_alerts(asha)["possible_double_counts"] == 0

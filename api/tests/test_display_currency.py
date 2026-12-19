"""Totals in the user's display currency (S-12.3, architecture §6.2): worked out when read, at the
rate for the invoice's own date, and never stored.

Rates come from the ECB fixture (`tests/fixtures/fx/`), as in `test_invoice_fx`. No test calls the
network or an AI service.
"""

import uuid
from collections.abc import Iterator
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.fx import ecb
from app.fx.rates import rate, store_ecb
from app.models import Invoice, User
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in
from tests.test_invoice_fx import FIXTURES, FRIDAY, MONDAY, data, saved


@pytest.fixture
def rates(db: Session) -> None:
    with system_session() as system:
        store_ecb(system, ecb.parse_csv((FIXTURES / "eurofxref-hist.csv").read_text()))
        system.commit()


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def inr_per_aed(day: Any) -> Decimal:
    with system_session() as db:
        return rate(db, day, "AED", "INR").rate


def in_inr(aed: str, day: Any) -> Decimal:
    return (Decimal(aed) * inr_per_aed(day)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def show_in(client: TestClient, currency: str) -> None:
    assert client.patch("/auth/me", json={"display_currency": currency}).status_code == 200


def stored(user_id: uuid.UUID) -> list[tuple[Any, ...]]:
    with user_session(user_id) as db:
        return [
            (i.id, i.currency, i.grand_total, i.fx_rate, i.grand_total_aed, i.updated_at)
            for i in db.scalars(select(Invoice).order_by(Invoice.id))
        ]


@pytest.mark.usefixtures("rates")
def test_switching_to_inr_changes_every_total_and_nothing_stored(
    asha: User, asha_client: TestClient
) -> None:
    aed_id = saved(asha.id, data(currency="AED", date=MONDAY))
    inr_id = saved(asha.id, data(currency="INR", date=FRIDAY))
    before = stored(asha.id)

    page = asha_client.get("/invoices").json()
    assert page["display_currency"] == "AED"
    by_id = {row["id"]: row for row in page["items"]}
    assert by_id[str(aed_id)]["grand_total_display"] == "21.00"
    assert by_id[str(inr_id)]["grand_total_display"] == by_id[str(inr_id)]["grand_total_aed"]

    show_in(asha_client, "INR")
    page = asha_client.get("/invoices").json()
    assert page["display_currency"] == "INR"
    by_id = {row["id"]: row for row in page["items"]}
    # An AED invoice at its own date's rate; an INR invoice is its own amount, with no round trip.
    assert Decimal(by_id[str(aed_id)]["grand_total_display"]) == in_inr("21.00", MONDAY)
    assert by_id[str(inr_id)]["grand_total_display"] == "21.00"
    # The stored amounts still come back as they were.
    assert by_id[str(aed_id)]["grand_total_aed"] == "21.00"

    detail = asha_client.get(f"/invoices/{aed_id}").json()
    assert detail["display_currency"] == "INR"
    assert Decimal(detail["grand_total_display"]) == in_inr("21.00", MONDAY)

    assert stored(asha.id) == before


def test_without_a_rate_the_display_total_is_empty(asha: User, asha_client: TestClient) -> None:
    invoice_id = saved(asha.id, data(currency="AED", date=FRIDAY))  # no rates loaded
    show_in(asha_client, "INR")
    [row] = asha_client.get("/invoices").json()["items"]
    assert row["grand_total_aed"] == "21.00"
    assert row["grand_total_display"] is None
    detail = asha_client.get(f"/invoices/{invoice_id}").json()
    assert detail["grand_total_display"] is None


def test_a_pegged_display_currency_needs_no_stored_rate(
    asha: User, asha_client: TestClient
) -> None:
    saved(asha.id, data(currency="AED", date=FRIDAY))
    show_in(asha_client, "USD")
    [row] = asha_client.get("/invoices").json()["items"]
    assert row["grand_total_display"] == "5.72"  # 21 / 3.6725 = 5.7182


def test_another_users_setting_doesnt_change_mine(
    db: Session, asha: User, asha_client: TestClient
) -> None:
    ben = make_user(db, email="ben@example.com", name="Ben")
    with signed_in(ben.email) as ben_client:
        show_in(ben_client, "USD")
    saved(asha.id, data(currency="AED", date=FRIDAY))
    page = asha_client.get("/invoices").json()
    assert page["display_currency"] == "AED"
    assert page["items"][0]["grand_total_display"] == "21.00"

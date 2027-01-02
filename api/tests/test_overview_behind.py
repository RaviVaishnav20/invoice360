"""What is behind an Overview row (S-34.9): the Invoices and Transactions tabs list exactly what
the Overview counted for a category, merchant, country or "Paid from" row, in the same range and
with the same filters; and an invoice can name the account it was paid with.

The scenario is S-34.4's December (`tests.test_overview_filters`), plus one invoice with nothing
known: no date (counted on its upload day), no merchant, no country and no items. No test calls
an AI service.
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
from app.models import Invoice, PaymentLink, Transaction, User, UserRole
from app.overview import service as overview_service
from app.overview.behind import Row
from app.overview.filters import BadFilter
from tests.helpers import make_user, signed_in
from tests.test_overview import add_invoice
from tests.test_overview_filters import RANGE, TODAY, December
from tests.test_spend_ledger import category, tree  # noqa: F401

D = Decimal
UPLOADED = dt.datetime(2026, 12, 10, 9, 0, tzinfo=dt.UTC)


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview_service, "today", lambda *_: TODAY)


@pytest.fixture
def asha(db: Session, tree: None) -> User:  # noqa: F811
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


class Scenario(December):
    def __init__(self, db: Session, user_id: uuid.UUID) -> None:
        super().__init__(db, user_id)
        self.user_id = user_id
        self.unknown = add_invoice(
            user_id,
            date=None,
            uploaded=UPLOADED,
            total="50.00",
            country=None,  # type: ignore[arg-type]
        )
        with user_session(user_id) as session:
            # The split payment is the user's own (S-28.2): matching, run again when an invoice
            # names its account, keeps it.
            session.execute(
                update(PaymentLink).where(PaymentLink.user_id == user_id).values(status="user")
            )
            session.commit()
            self.txns = {
                (t.merchant or t.txn_type): t.id
                for t in session.scalars(
                    select(Transaction).where(
                        Transaction.user_id == user_id, Transaction.direction == "debit"
                    )
                )
            }


@pytest.fixture
def scenario(db: Session, asha: User) -> Scenario:
    return Scenario(db, asha.id)


def invoices(client: TestClient, behind: str, **params: Any) -> dict[str, Any]:
    response = client.get("/invoices", params={**RANGE, "behind": behind, **params})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def invoice_ids(client: TestClient, behind: str, **params: Any) -> set[uuid.UUID]:
    return {uuid.UUID(i["id"]) for i in invoices(client, behind, **params)["items"]}


def txn_ids(client: TestClient, behind: str, **params: Any) -> set[uuid.UUID]:
    response = client.get("/transactions", params={**RANGE, "behind": behind, **params})
    assert response.status_code == 200, response.text
    return {uuid.UUID(i["id"]) for i in response.json()["items"]}


def overview(client: TestClient, **params: Any) -> dict[str, Any]:
    response = client.get("/overview", params={**RANGE, **params})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def paid_from(client: TestClient, **params: Any) -> list[dict[str, Any]]:
    response = client.get("/accounts/paid-from", params={**RANGE, **params})
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


# --- Each kind of row lists exactly what it counts ------------------------------------------


def test_merchant_rows(client: TestClient, scenario: Scenario) -> None:
    s = scenario
    assert invoice_ids(client, f"merchant:{s.sharaf}") == {s.split}
    assert invoice_ids(client, f"merchant:{s.carrefour}") == {s.unlinked}
    assert invoice_ids(client, "merchant:unknown") == {s.unknown}  # undated: its upload day
    assert invoice_ids(client, "merchant:name:Emarat") == set()
    assert txn_ids(client, "merchant:name:Emarat") == {s.txns["Emarat"]}
    assert txn_ids(client, "merchant:unknown") == set()  # cash and transfer costs aren't listed


def test_category_rows(client: TestClient, scenario: Scenario) -> None:
    s = scenario
    assert invoice_ids(client, f"category:{s.groceries}") == {s.split, s.unlinked}
    assert invoice_ids(client, f"category:{s.electronics}") == {s.split}
    assert invoice_ids(client, f"category:{s.produce}") == {s.unlinked}  # a leaf
    assert invoice_ids(client, f"category:{s.groceries}:own") == set()  # nothing on the parent
    assert invoice_ids(client, "category:none") == {s.unknown}
    assert txn_ids(client, "category:none") == {s.txns["Careem Pay"]}
    assert txn_ids(client, "category:cash") == {s.txns["cash_withdrawal"]}
    transfers = category("Transfers to others")
    assert txn_ids(client, f"category:{transfers}") == {s.txns["Ravi Kumar"]}
    assert invoice_ids(client, f"category:{transfers}") == set()
    fees = category("Bank and transfer fees")
    assert txn_ids(client, f"category:{fees}") == {s.txns["own_transfer"]}


def test_country_rows(client: TestClient, scenario: Scenario) -> None:
    s = scenario
    assert invoice_ids(client, "country:AE") == {s.split, s.unlinked}
    assert invoice_ids(client, "country:unknown") == {s.unknown}


def test_account_rows_and_paid_with(client: TestClient, scenario: Scenario) -> None:
    s = scenario
    assert invoice_ids(client, f"account:{s.card}") == {s.split}
    assert txn_ids(client, f"account:{s.card}") == {s.txns["Emarat"]}
    assert invoice_ids(client, f"account:{s.bank}") == {s.split}
    assert invoice_ids(client, "account:unlinked") == {s.unlinked}
    # Uploaded after the newest bank row: no statement could show it yet (S-35.8).
    assert invoice_ids(client, "account:awaiting") == {s.unknown}

    response = client.put(f"/invoices/{s.unlinked}/paid-with", json={"account_id": str(s.card)})
    assert response.status_code == 200, response.text
    assert response.json()["paid_account_id"] == str(s.card)
    assert invoice_ids(client, f"account:{s.card}") == {s.split, s.unlinked}
    assert invoice_ids(client, "account:unlinked") == set()
    card = next(i for i in paid_from(client) if i["key"] == str(s.card))
    assert card["amount"]["aed"] == "340.00"  # 200 of Sharaf, Emarat 40 and Carrefour 100
    assert (card["invoices"], card["bank_rows"]) == (2, 1)
    with user_session(s.user_id) as session:
        assert session.get_one(Invoice, s.unlinked).paid_by_type == "card"

    cleared = client.put(f"/invoices/{s.unlinked}/paid-with", json={"account_id": None})
    assert cleared.status_code == 200
    assert cleared.json()["paid_account_id"] is None
    assert invoice_ids(client, "account:unlinked") == {s.unlinked}


def test_the_overview_counts_match_the_lists(client: TestClient, scenario: Scenario) -> None:
    """Every row's counts are the length of the lists its link opens."""
    body = overview(client)
    selectors: list[tuple[str, dict[str, Any]]] = []
    for item in body["categories"]["items"]:
        value = "cash" if item["cash_unaccounted"] else item["id"] or "none"
        selectors.append((f"category:{value}", item))
    for item in body["merchants"]:
        value = item["id"] or (f"name:{item['name']}" if item["name"] else "unknown")
        selectors.append((f"merchant:{value}", item))
    for item in body["countries"]:
        selectors.append((f"country:{item['country'] or 'unknown'}", item))
    for item in paid_from(client):
        selectors.append((f"account:{item['key']}", item))
    drilled = overview(client, category_id=str(scenario.groceries))["categories"]["items"]
    for item in drilled:
        selectors.append((f"category:{item['id']}", item))
    assert len(selectors) > 15
    for selector, item in selectors:
        listed = invoices(client, selector)
        assert listed["total"] == item["invoices"], selector
        assert listed["bank_rows"] == item["bank_rows"], selector
        assert len(txn_ids(client, selector)) == item["bank_rows"], selector

    rows = {c["name"]: c for c in body["categories"]["items"]}
    assert (rows["Groceries"]["invoices"], rows["Groceries"]["bank_rows"]) == (2, 0)
    assert (rows[None]["invoices"], rows[None]["bank_rows"]) == (1, 1)  # a mixed row
    assert (rows["Transfers to others"]["invoices"], rows["Transfers to others"]["bank_rows"]) == (
        0,
        1,
    )


def test_the_listed_invoices_add_up_to_the_row(client: TestClient, scenario: Scenario) -> None:
    """Leaving out what a row lists takes its whole amount off the Overview."""
    body = overview(client)
    for merchant in body["merchants"]:
        if merchant["id"] is None:
            continue
        without = overview(client, exclude_merchant=merchant["id"])
        listed = invoices(client, f"merchant:{merchant['id']}")["items"]
        removed = D(body["cards"]["in_range"]["aed"]) - D(without["cards"]["in_range"]["aed"])
        assert removed == sum((D(i["grand_total_aed"]) for i in listed), D(0))
        assert removed == D(merchant["amount"]["aed"])


def test_the_overview_filters_are_kept(client: TestClient, scenario: Scenario) -> None:
    s = scenario
    groceries = f"category:{s.groceries}"
    assert invoice_ids(client, groceries, exclude_merchant=str(s.sharaf)) == {s.unlinked}
    # Leaving out the card keeps the bank's part of the Sharaf invoice.
    assert invoice_ids(client, f"category:{s.electronics}", exclude_account=str(s.card)) == {
        s.split
    }
    assert invoice_ids(client, groceries, exclude_account=[str(s.card), str(s.bank)]) == {
        s.unlinked
    }
    # Out of the range, nothing.
    assert invoice_ids(client, groceries, date_from="2026-11-01", date_to="2026-11-30") == set()
    assert invoice_ids(client, groceries, country="IN") == set()


def test_the_name_and_bank_rows(client: TestClient, scenario: Scenario) -> None:
    s = scenario
    assert invoices(client, f"merchant:{s.sharaf}")["behind_name"].startswith("Sharaf DG")
    assert invoices(client, f"category:{s.groceries}")["behind_name"] == "Groceries"
    assert invoices(client, "merchant:unknown")["behind_name"] is None
    assert invoices(client, f"account:{s.card}")["behind_name"].endswith("••1000")
    mixed = invoices(client, "category:none")
    assert (mixed["total"], mixed["bank_rows"]) == (1, 1)
    # No stopped documents in the list behind a row.
    assert all(i["kind"] == "invoice" for i in mixed["items"])


def test_plain_filters_take_unknown(client: TestClient, scenario: Scenario) -> None:
    def ids(**params: Any) -> set[uuid.UUID]:
        response = client.get("/invoices", params=params)
        assert response.status_code == 200, response.text
        return {uuid.UUID(i["id"]) for i in response.json()["items"] if i["kind"] == "invoice"}

    s = scenario
    assert ids(merchant_id="unknown") == {s.unknown}
    assert ids(merchant_id=["unknown", str(s.sharaf)]) == {s.unknown, s.split}
    assert ids(country="unknown") == {s.unknown}
    assert client.get("/invoices", params={"merchant_id": "nope"}).status_code == 422


def test_bad_selectors(client: TestClient, scenario: Scenario) -> None:
    for selector in ("merchant", "planet:x", "category:nope", "country:ARE", "merchant:name: "):
        response = client.get("/invoices", params={"behind": selector})
        assert response.status_code == 422, selector
        with pytest.raises(BadFilter):
            Row.parse(selector)
    bad_range = client.get(
        "/invoices",
        params={"behind": "merchant:unknown", "date_from": "2026-12-31", "date_to": "2026-12-01"},
    )
    assert bad_range.status_code == 400


# --- Isolation and the admin ------------------------------------------------------------------


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


def test_another_user_sees_nothing_behind_a_row(
    client: TestClient, scenario: Scenario, ben: User
) -> None:
    s = scenario
    with signed_in(ben.email) as other:
        for selector in (f"merchant:{s.sharaf}", f"category:{s.groceries}", "merchant:unknown"):
            assert invoice_ids(other, selector) == set(), selector
            assert txn_ids(other, selector) == set(), selector
        assert invoice_ids(other, f"account:{s.card}") == set()
        assert other.get("/accounts/paid-from", params=RANGE).json()["items"] == []
        # Neither A's invoice nor A's account can be used.
        gone = other.put(f"/invoices/{s.unlinked}/paid-with", json={"account_id": None})
        assert gone.status_code == 404
    with signed_in(ben.email) as other:
        mine = add_invoice(ben.id, date=dt.date(2026, 12, 3), total="10.00")
        response = other.put(f"/invoices/{mine}/paid-with", json={"account_id": str(s.card)})
        assert response.status_code == 422
    with user_session(s.user_id) as session:
        assert session.get_one(Invoice, s.unlinked).paid_account_id is None


@pytest.fixture
def viewing(db: Session, asha: User) -> Iterator[TestClient]:
    admin = make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)
    with signed_in(admin.email) as c:
        assert c.post("/admin/view-as", json={"user_id": str(asha.id)}).status_code == 200
        yield c


def test_view_as(viewing: TestClient, client: TestClient, scenario: Scenario) -> None:
    s = scenario
    seen = invoices(viewing, f"category:{s.groceries}")
    assert {uuid.UUID(i["id"]) for i in seen["items"]} == {s.split, s.unlinked}
    assert seen["bank_rows"] is None  # no Transactions tab for the admin
    for params in (
        {"behind": f"account:{s.card}"},
        {"behind": "merchant:unknown", "exclude_account": str(s.card)},
        {"behind": "merchant:unknown", "exclude_transfers": "true"},
    ):
        response = viewing.get("/invoices", params={**RANGE, **params})
        assert response.status_code == 403, params
    own = {
        c["name"]: (c["invoices"], c["bank_rows"]) for c in overview(client)["categories"]["items"]
    }
    shown = {
        c["name"]: (c["invoices"], c["bank_rows"]) for c in overview(viewing)["categories"]["items"]
    }
    # The admin never sees that a transfer exists (§13): its cost is a fee with no bank row.
    assert own.pop("Bank and transfer fees") == (0, 1)
    assert shown.pop("Bank and transfer fees") == (0, 0)
    # Nor money sent to others (S-34.27).
    assert own.pop("Transfers to others") == (0, 1)
    assert shown == own
    assert viewing.put(
        f"/invoices/{s.unlinked}/paid-with", json={"account_id": None}
    ).status_code in (
        401,
        403,
    )

"""Overview filters (S-34.4): leave out transfers, accounts and cards, categories and merchants.

One user's December, written straight to the database (as `tests.test_spend_ledger` does):

| Line                                                  | AED     | Paid from     |
|-------------------------------------------------------|---------|---------------|
| Sharaf DG invoice: Laptop 200, Dairy 100              | 300.00  | card 200, bank 100 |
| Carrefour invoice: Produce 100                        | 100.00  | not linked    |
| Emarat (statement), Fuel and transport                | 40.00   | card          |
| Ravi Kumar, sent to others, Transfers to others       | 400.00  | bank          |
| Careem Pay wallet top-up, uncategorised               | 150.00  | bank          |
| Cost of a transfer to the INR account                 | 14.40   | bank          |
| Cash withdrawn, no receipts: Cash (unaccounted)       | 500.00  | bank          |

Total 1504.40; purchases 5 (two invoices and three statement rows). Each filter must take away
exactly what it leaves out, everywhere on the Overview, and "Paid from" must add up to it. No test
calls an AI service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.db import user_session
from app.models import Transaction, TransferPair, User, UserRole
from app.overview import service as overview_service
from tests.helpers import make_user, signed_in
from tests.test_overview import add_invoice, add_merchant
from tests.test_spend_ledger import CREDIT, DEC, Books, category, link, tree  # noqa: F401

D = Decimal
S = overview_service
TODAY = dt.date(2026, 12, 15)
RANGE = {"date_from": "2026-12-01", "date_to": "2026-12-31"}
TOTAL = D("1504.40")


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


class December:
    """The scenario in the module docstring, for one user."""

    def __init__(self, db: Session, user_id: uuid.UUID) -> None:
        books = Books(user_id)
        self.card = books.account("credit_card")
        self.bank = books.account("current")
        inr = books.account(currency="INR", bank="HDFC Bank")
        self.sharaf = add_merchant(db, f"Sharaf DG {uuid.uuid4().hex[:6]}")
        self.carrefour = add_merchant(db, f"Carrefour {uuid.uuid4().hex[:6]}")
        self.laptop, self.dairy = category("Laptop"), category("Dairy")
        self.produce, self.groceries = category("Produce"), category("Groceries")
        self.electronics = category("Electronics")

        self.split = add_invoice(
            user_id,
            date=DEC,
            total="300.00",
            merchant_id=self.sharaf,
            lines=[("200.00", self.laptop), ("100.00", self.dairy)],
        )
        link(user_id, self.split, books.row(self.card, "200.00", merchant="Sharaf DG"), "200.00")
        link(user_id, self.split, books.row(self.bank, "100.00", merchant="Sharaf DG"), "100.00")
        self.unlinked = add_invoice(
            user_id,
            date=DEC,
            total="100.00",
            merchant_id=self.carrefour,
            lines=[("100.00", self.produce)],
        )
        books.row(self.card, "40.00", merchant="Emarat", category_name="Fuel and transport")
        books.row(
            self.bank,
            "400.00",
            "sent_to_others",
            merchant="Ravi Kumar",
            category_name="Transfers to others",
        )
        books.row(self.bank, "150.00", "wallet_topup", merchant="Careem Pay")
        sent = books.row(self.bank, "1000.00", "own_transfer", day=dt.date(2026, 12, 4))
        received = books.row(
            inr,
            "22400.00",
            "own_transfer",
            direction=CREDIT,
            aed="985.60",
            day=dt.date(2026, 12, 5),
        )
        with user_session(user_id) as session:
            session.add(
                TransferPair(
                    user_id=user_id,
                    debit_txn_id=sent,
                    credit_txn_id=received,
                    kind="cross_currency",
                    cost_aed=D("14.40"),
                )
            )
            session.commit()
        books.row(self.bank, "500.00", "cash_withdrawal", category_name="Cash")
        self.books = books


@pytest.fixture
def december(db: Session, asha: User) -> December:
    return December(db, asha.id)


def overview(client: TestClient, **params: Any) -> dict[str, Any]:
    response = client.get("/overview", params={**RANGE, **params})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def in_range(body: dict[str, Any]) -> Decimal:
    return D(body["cards"]["in_range"]["aed"])


def categories(body: dict[str, Any]) -> dict[str | None, str]:
    return {c["name"]: c["amount"]["aed"] for c in body["categories"]["items"]}


def paid_from_total(client: TestClient, **params: Any) -> Decimal:
    response = client.get("/accounts/paid-from", params={**RANGE, **params})
    assert response.status_code == 200, response.text
    return sum((D(s["amount"]["aed"]) for s in response.json()["items"]), D(0))


def test_unfiltered(client: TestClient, december: December) -> None:
    body = overview(client)
    assert in_range(body) == TOTAL
    assert body["cards"]["purchase_count"] == 5
    assert paid_from_total(client) == TOTAL


def test_leaving_out_transfers(client: TestClient, december: December) -> None:
    body = overview(client, exclude_transfers="true")
    left_out = D("400.00") + D("150.00") + D("14.40")
    assert in_range(body) == TOTAL - left_out
    assert body["cards"]["purchase_count"] == 3
    names = categories(body)
    assert "Transfers to others" not in names
    assert "Bank and transfer fees" not in names
    assert None not in names  # the top-up was the only uncategorised line
    statement_rows = {r["merchant"] for r in body["recent"] if r["kind"] == "statement"}
    assert statement_rows == {"Emarat"}
    assert paid_from_total(client, exclude_transfers="true") == TOTAL - left_out


def test_leaving_out_an_account_keeps_the_part_others_paid(
    client: TestClient, december: December
) -> None:
    body = overview(client, exclude_account=str(december.card))
    assert in_range(body) == TOTAL - D("240.00")  # its 200 of the Sharaf invoice and Emarat
    names = categories(body)
    # The Sharaf invoice keeps the bank's third, shared over its lines as before.
    assert names["Electronics"] == "66.67"
    assert names["Groceries"] == "133.33"
    assert "Fuel and transport" not in names
    assert body["cards"]["purchase_count"] == 4
    found = client.get(
        "/accounts/paid-from", params={**RANGE, "exclude_account": str(december.card)}
    ).json()["items"]
    assert str(december.card) not in {s["key"] for s in found}
    assert paid_from_total(client, exclude_account=str(december.card)) == TOTAL - D("240.00")


def test_leaving_out_the_bank_and_the_unlinked(client: TestClient, december: December) -> None:
    body = overview(client, exclude_account=[str(december.bank), "unlinked"])
    # Left: the card's 200 of the Sharaf invoice and Emarat.
    assert in_range(body) == D("240.00")
    assert categories(body) == {
        "Electronics": "133.33",
        "Groceries": "66.67",
        "Fuel and transport": "40.00",
    }
    assert paid_from_total(client, exclude_account=[str(december.bank), "unlinked"]) == D("240.00")


def test_leaving_out_a_category_takes_its_sub_categories_and_only_their_lines(
    client: TestClient, december: December
) -> None:
    params = {"exclude_category": str(december.groceries)}
    body = overview(client, **params)
    assert in_range(body) == TOTAL - D("200.00")  # Dairy 100 and Produce 100
    names = categories(body)
    assert "Groceries" not in names
    assert names["Electronics"] == "200.00"
    # The Sharaf invoice still counts (for its laptop); the Carrefour one is gone.
    assert body["cards"]["purchase_count"] == 4
    merchants = {m["id"]: m["amount"]["aed"] for m in body["merchants"]}
    assert merchants[str(december.sharaf)] == "200.00"
    assert str(december.carrefour) not in merchants
    assert paid_from_total(client, **params) == TOTAL - D("200.00")

    child = overview(client, exclude_category=str(december.dairy))
    assert in_range(child) == TOTAL - D("100.00")


def test_uncategorised_and_unaccounted_cash(client: TestClient, december: December) -> None:
    assert in_range(overview(client, exclude_category="none")) == TOTAL - D("150.00")
    body = overview(client, exclude_category="cash")
    assert in_range(body) == TOTAL - D("500.00")
    assert not any(c["cash_unaccounted"] for c in body["categories"]["items"])


def test_leaving_out_merchants(client: TestClient, december: December) -> None:
    body = overview(client, exclude_merchant=[str(december.sharaf), "name:emarat"])
    assert in_range(body) == TOTAL - D("340.00")
    merchant_names = {m["name"] for m in body["merchants"]}
    assert "Emarat" not in merchant_names
    assert str(december.sharaf) not in {m["id"] for m in body["merchants"]}
    countries = {c["country"]: c["amount"]["aed"] for c in body["countries"]}
    assert sum(D(v) for v in countries.values()) == TOTAL - D("340.00")
    params = {"exclude_merchant": [str(december.sharaf), "name:emarat"]}
    assert paid_from_total(client, **params) == TOTAL - D("340.00")


def test_a_statement_row_named_like_a_left_out_merchant_goes_too(
    db: Session, client: TestClient, asha: User
) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    name = f"Noon {uuid.uuid4().hex[:6]}"
    noon = add_merchant(db, name)
    add_invoice(asha.id, date=DEC, total="80.00", merchant_id=noon)
    books.row(card, "20.00", merchant=name.upper())
    assert in_range(overview(client)) == D("100.00")
    assert in_range(overview(client, exclude_merchant=str(noon))) == D("0.00")


def test_filters_combine_and_follow_the_trend_and_cards(
    client: TestClient, december: December
) -> None:
    body = overview(
        client, exclude_account=str(december.card), exclude_category=str(december.groceries)
    )
    # Sharaf: the bank's third (100), its laptop part (2/3) → 66.67; Carrefour, Emarat out.
    expected = D("66.67") + D("400.00") + D("150.00") + D("14.40") + D("500.00")
    assert in_range(body) == expected
    assert D(body["cards"]["this_month"]["aed"]) == expected
    assert D(body["cards"]["year_to_date"]["aed"]) == expected
    december_point = next(p for p in body["trend"] if p["month"] == "2026-12-01")
    assert D(december_point["amount"]["aed"]) == expected
    assert sum(D(v) for v in categories(body).values()) == expected
    total = paid_from_total(
        client, exclude_account=str(december.card), exclude_category=str(december.groceries)
    )
    assert total == expected


def test_the_alerts_follow_the_filters(
    db: Session, client: TestClient, asha: User, december: December
) -> None:
    from app.models import DocumentStatus

    add_invoice(
        asha.id,
        date=DEC,
        total="30.00",
        merchant_id=december.sharaf,
        status=DocumentStatus.NEEDS_REVIEW,
        lines=[("30.00", december.laptop)],
    )
    row = december.books.row(december.card, "12.00", merchant="Spinneys")
    with user_session(asha.id) as session:
        session.execute(update(Transaction).where(Transaction.id == row).values(amount_aed=None))
        session.commit()
    alerts = overview(client)["alerts"]
    assert alerts["needs_review"] == 1
    assert alerts["not_converted"] == 1
    assert overview(client, exclude_merchant=str(december.sharaf))["alerts"]["needs_review"] == 0
    assert (
        overview(client, exclude_category=str(december.electronics))["alerts"]["needs_review"] == 0
    )
    assert overview(client, exclude_account=str(december.card))["alerts"]["not_converted"] == 0
    assert overview(client, exclude_account="unlinked")["alerts"]["needs_review"] == 0
    assert overview(client, exclude_account=str(december.bank))["alerts"] == alerts


def test_other_users_data_never_shows(db: Session, client: TestClient, december: December) -> None:
    ravi = make_user(db, email="ravi@example.com", name="Ravi")
    theirs = December(db, ravi.id)
    assert in_range(overview(client)) == TOTAL
    # Their ids change nothing here.
    assert (
        in_range(
            overview(
                client,
                exclude_account=str(theirs.card),
                exclude_merchant=str(theirs.sharaf),
            )
        )
        == TOTAL
    )
    with signed_in(ravi.email) as other:
        assert in_range(overview(other, exclude_account=str(december.card))) == TOTAL
        options = other.get("/overview/options", params=RANGE).json()
        assert str(december.card) not in {a["key"] for a in options["accounts"]}
        assert str(december.sharaf) not in {m["key"] for m in options["merchants"]}


def test_bad_values_are_refused(client: TestClient) -> None:
    for params in (
        {"exclude_account": "not-an-id"},
        {"exclude_category": "groceries"},
        {"exclude_merchant": "name:"},
        {"exclude_merchant": "12"},
    ):
        response = client.get("/overview", params=params)
        assert response.status_code == 422, params
        assert client.get("/accounts/paid-from", params=params).status_code == 422


def test_the_options(client: TestClient, december: December) -> None:
    body = client.get("/overview/options", params=RANGE).json()
    keys = [a["key"] for a in body["accounts"]]
    assert keys[:2] == [str(december.card), str(december.bank)]
    assert keys[-2:] == ["cash", "unlinked"]
    merchants = {m["key"]: m["amount"]["aed"] for m in body["merchants"]}
    assert merchants[str(december.sharaf)] == "300.00"
    assert merchants["name:Emarat"] == "40.00"
    names = [c["name"] for c in body["categories"] if c["parent_id"] is None]
    assert names[:3] == ["Groceries", "Dining", "Electronics"]  # the tree's order
    assert {"Dairy", "Cash"} <= {c["name"] for c in body["categories"]}


# --- Admin "view as" (§13) ----------------------------------------------------------------------


@pytest.fixture
def viewing(db: Session, asha: User) -> Iterator[TestClient]:
    admin = make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)
    with signed_in(admin.email) as c:
        assert c.post("/admin/view-as", json={"user_id": str(asha.id)}).status_code == 200
        yield c


def test_view_as_uses_category_and_merchant_filters(
    client: TestClient, viewing: TestClient, december: December
) -> None:
    transfers = str(category("Transfers to others"))
    for params in (
        {},
        {"exclude_category": str(december.groceries)},
        {"exclude_merchant": [str(december.sharaf), "name:Emarat"]},
    ):
        # The admin sees what the user does without money sent to others (S-34.27).
        excluded = [
            transfers,
            *([params["exclude_category"]] if "exclude_category" in params else []),
        ]
        own = overview(client, **{**params, "exclude_category": excluded})
        seen = overview(viewing, **params)
        assert seen["cards"] == own["cards"], params
        # Without the counts behind each row: the admin sees no transfer's bank row (S-34.9,
        # `tests.test_overview_behind`).
        assert _amounts(seen["categories"]) == _amounts(own["categories"]), params


def _amounts(categories: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {k: v for k, v in item.items() if k not in ("invoices", "bank_rows")}
        for item in categories["items"]
    ]


def test_view_as_refuses_account_and_transfer_filters(
    viewing: TestClient, december: December
) -> None:
    for params in ({"exclude_account": str(december.card)}, {"exclude_transfers": "true"}):
        response = viewing.get("/overview", params={**RANGE, **params})
        assert response.status_code == 403, params
    options = viewing.get("/overview/options", params=RANGE)
    assert options.status_code == 200
    body = options.json()
    assert body["accounts"] is None
    assert body["merchants"]  # spending the admin may see

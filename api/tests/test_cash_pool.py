"""The cash pool and wallet top-ups (S-27.4, architecture §10.3).

First the pool maths, read from the spend ledger's `cash` lines (S-29.1): a month and currency's
cash receipts draw down its withdrawals, never below zero, and two currencies (or two months) never
share a pool. Then the Overview: the acceptance criteria (AED 500 withdrawn and a AED 120 cash
restaurant receipt give Restaurants 120, Cash (unaccounted) 380, total 500), receipts over the
pool, cash taken abroad, what never fills the pool, the country filter, another user's cash and
an admin's "view as". Last, wallet top-ups: spend, unless the wallet is one of the user's
accounts.

Rows are written straight to the database and typed by the rules; no test calls an AI service.
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.admin.spending import as_app_admin
from app.admin.views import ADMIN_VIEWS
from app.db import user_session
from app.ledger import SPEND_LEDGER
from app.models import ExcludedReason, Invoice, SpendStatus, Transaction, User
from app.overview import service
from app.statements.spend import status_of
from tests.helpers import make_user, signed_in
from tests.test_overview import TODAY, add_category, add_invoice
from tests.test_transfers import DEBIT, Book, state

D = Decimal
DEC = dt.date(2026, 12, 3)
NOV = dt.date(2026, 11, 20)
DEC_RANGE = {"date_from": "2026-12-01", "date_to": "2026-12-31"}


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "today", lambda: TODAY)


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben Thomas")


# --- The pool maths, in the spend ledger's `cash` lines (S-29.1) ---


def cash_lines(user_id: uuid.UUID) -> list[tuple[dt.date, Decimal]]:
    """The user's unaccounted cash lines: (day, AED to the fils), by day."""
    ledger = SPEND_LEDGER.c
    with user_session(user_id) as db:
        rows = db.execute(
            select(ledger.day, ledger.aed).where(ledger.kind == "cash").order_by(ledger.day)
        ).all()
    return [(day, aed.quantize(D("0.01"))) for day, aed in rows]


def receipt(user_id: uuid.UUID, total: str, currency: str = "AED", day: dt.date = DEC) -> None:
    aed = None if currency == "AED" else "1.00"
    invoice = add_invoice(user_id, date=day, total=total, aed=aed, currency=currency)
    paid_in_cash(user_id, invoice)


def test_cash_receipts_draw_down_the_pool(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    withdraw(book, current, "300.00")
    withdraw(book, current, "200.00")
    receipt(asha.id, "120.00")
    # 500 withdrawn, 120 drawn: 380 unaccounted, spread 3 to 2.
    assert sorted(cash_lines(asha.id)) == [(DEC, D("152.00")), (DEC, D("228.00"))]


def test_the_pool_never_goes_below_zero(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    withdraw(book, current, "100.00")
    receipt(asha.id, "90.00")
    receipt(asha.id, "60.00")
    assert cash_lines(asha.id) == []  # all drawn; the 50 over it is invoice spend
    # A cash refund can't add to the pool.
    withdraw(book, current, "100.00", day=NOV)
    receipt(asha.id, "-30.00", day=NOV)
    assert cash_lines(asha.id) == [(NOV, D("100.00"))]


def test_two_currencies_and_two_months_never_share_a_pool(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    withdraw(book, current, "500.00")
    withdraw(book, current, "440.00", foreign=("10000.00", "INR"))
    withdraw(book, current, "200.00", day=NOV)
    receipt(asha.id, "120.00")
    receipt(asha.id, "2500.00", "INR")
    receipt(asha.id, "300.00", "INR", day=NOV)  # no INR cash in November: invoice spend
    # In AED, each withdrawal keeps its share: INR 7500 of 10000 is 75% of AED 440.
    assert sorted(cash_lines(asha.id)) == [
        (NOV, D("200.00")),
        (DEC, D("330.00")),
        (DEC, D("380.00")),
    ]


def test_the_unaccounted_cash_is_spread_over_the_withdrawals(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    withdraw(book, current, "300.00", day=dt.date(2026, 12, 2))
    withdraw(book, current, "100.00", day=dt.date(2026, 12, 20))
    no_rate = withdraw(book, current, "100.00")  # fills the pool, adds no AED
    with user_session(asha.id) as db:
        db.execute(update(Transaction).where(Transaction.id == no_rate).values(amount_aed=None))
        db.commit()
    receipt(asha.id, "250.00")
    # 500 withdrawn, 250 drawn: half of each withdrawal is unaccounted.
    assert cash_lines(asha.id) == [
        (dt.date(2026, 12, 2), D("150.00")),
        (dt.date(2026, 12, 20), D("50.00")),
    ]


# --- The Overview ---


def withdraw(
    book: Book,
    account: uuid.UUID,
    amount: str,
    *,
    aed: str | None = None,
    foreign: tuple[str, str] | None = None,
    day: dt.date = DEC,
) -> uuid.UUID:
    """A cash withdrawal at an ATM, typed by the rules, with its AED amount."""
    (row,) = book.statement(account, [("ATM CASH WITHDRAWAL DUBAI MALL", amount, DEBIT, day)])
    with user_session(book.user_id) as db:
        values: dict[str, Any] = {"amount_aed": D(aed or amount)}
        if foreign:
            values |= {"foreign_amount": D(foreign[0]), "foreign_currency": foreign[1]}
        db.execute(update(Transaction).where(Transaction.id == row).values(**values))
        db.commit()
    return row


def paid_in_cash(user_id: uuid.UUID, invoice_id: uuid.UUID) -> None:
    with user_session(user_id) as db:
        db.execute(update(Invoice).where(Invoice.id == invoice_id).values(payment_method="cash"))
        db.commit()


def overview(client: TestClient, **params: Any) -> dict[str, Any]:
    response = client.get("/overview", params={**DEC_RANGE, **params})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def categories(body: dict[str, Any]) -> list[tuple[str | None, str, bool]]:
    return [
        (c["name"], c["amount"]["aed"], c["cash_unaccounted"]) for c in body["categories"]["items"]
    ]


def test_a_cash_receipt_comes_out_of_the_cash_withdrawn(asha: User) -> None:
    """The acceptance criteria."""
    restaurants = add_category("Restaurants")
    book = Book(asha.id)
    current = book.account("current", "3301")
    row = withdraw(book, current, "500.00")
    assert state(asha.id, row)[0::3] == ("cash_withdrawal", "spend")
    receipt = add_invoice(asha.id, date=DEC, total="120.00", lines=[("120.00", restaurants)])
    paid_in_cash(asha.id, receipt)

    with signed_in(asha.email) as client:
        body = overview(client)
    assert categories(body) == [
        ("Cash (unaccounted)", "380.00", True),
        ("Restaurants", "120.00", False),
    ]
    assert body["cards"]["in_range"]["aed"] == "500.00"
    assert body["cards"]["this_month"]["aed"] == "500.00"
    assert body["cards"]["purchase_count"] == 1
    assert body["trend"][-1]["amount"]["aed"] == "500.00"
    assert [(c["country"], c["amount"]["aed"]) for c in body["countries"]] == [("AE", "500.00")]


def test_receipts_over_the_pool_count_as_invoice_spend(asha: User) -> None:
    book = Book(asha.id)
    withdraw(book, book.account("current", "3301"), "100.00")
    for total in ("90.00", "60.00"):
        paid_in_cash(asha.id, add_invoice(asha.id, date=DEC, total=total))
    # A receipt paid by card never draws down the pool.
    add_invoice(asha.id, date=DEC, total="25.00")

    with signed_in(asha.email) as client:
        body = overview(client)
    assert categories(body) == [(None, "175.00", False)]
    assert body["cards"]["in_range"]["aed"] == "175.00"


def test_cash_taken_abroad_has_its_own_pool(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    withdraw(book, current, "440.00", foreign=("10000.00", "INR"))
    withdraw(book, current, "200.00")
    receipt = add_invoice(
        asha.id, date=DEC, total="2500.00", aed="110.00", currency="INR", country="IN"
    )
    paid_in_cash(asha.id, receipt)

    with signed_in(asha.email) as client:
        body = overview(client)
        # The country filter: the IN invoice, or the cash withdrawn from the AE account.
        india = overview(client, country="IN")
        uae = overview(client, country="AE")
    # INR 7500 of 10000 is unaccounted: AED 330; the AED cash is untouched.
    assert categories(body) == [("Cash (unaccounted)", "530.00", True), (None, "110.00", False)]
    assert body["cards"]["in_range"]["aed"] == "640.00"
    assert india["cards"]["in_range"]["aed"] == "110.00"
    assert uae["cards"]["in_range"]["aed"] == "530.00"


def test_what_never_fills_the_pool(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    to_exchange = withdraw(book, current, "300.00")
    withdraw(book, current, "50.00", day=NOV)  # another month
    with user_session(asha.id) as db:  # paired with an exchange house's remittance (S-27.2)
        db.execute(
            update(Transaction)
            .where(Transaction.id == to_exchange)
            .values(spend_status="excluded", excluded_reason="own_transfer")
        )
        db.commit()

    groceries = add_category("Groceries")
    with signed_in(asha.email) as client:
        body = overview(client)
        drilled = overview(client, category_id=str(groceries))
    assert categories(body) == []
    assert body["cards"]["in_range"]["aed"] == "0.00"
    assert body["cards"]["year_to_date"]["aed"] == "50.00"
    assert drilled["categories"]["items"] == []  # cash is never under a category


def test_a_drill_down_never_shows_cash(asha: User) -> None:
    fuel = add_category("Fuel")
    book = Book(asha.id)
    withdraw(book, book.account("current", "3301"), "500.00")
    add_invoice(asha.id, date=DEC, total="80.00", lines=[("80.00", add_category("Diesel", fuel))])
    with signed_in(asha.email) as client:
        drilled = overview(client, category_id=str(fuel))
    assert categories(drilled) == [("Diesel", "80.00", False)]


def test_another_users_cash_and_an_admins_view(asha: User, ben: User, db: Session) -> None:
    withdraw(Book(ben.id), Book(ben.id).account("current", "4402"), "700.00")
    book = Book(asha.id)
    withdraw(book, book.account("current", "3301"), "500.00")
    add_invoice(asha.id, date=DEC, total="20.00")

    with signed_in(asha.email) as client:
        assert overview(client)["cards"]["in_range"]["aed"] == "520.00"
    # The admin can't read transactions: their view counts the invoices only (S-29.4 adds cash).
    db.commit()
    with as_app_admin(db):
        result = service.overview(
            db, asha.id, "AED", DEC, dt.date(2026, 12, 31), source=ADMIN_VIEWS
        )
    assert result.in_range.aed == D("20.00")
    assert [is_cash for *_, is_cash in result.categories] == [False]


# --- Wallet top-ups ---


TOPUP = ("CAREEM PAY ADD MONEY", "150.00", DEBIT, DEC)


def test_a_wallet_top_up_is_spend_until_the_wallet_is_an_account(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    (topup,) = book.statement(current, [TOPUP])
    assert state(asha.id, topup)[0::3] == ("wallet_topup", "spend")

    with signed_in(asha.email) as client:
        added = client.post(
            "/accounts",
            json={"bank": "Careem Pay", "country": "AE", "type": "wallet", "currency": "AED"},
        )
        assert added.status_code == 201, added.text
        assert state(asha.id, topup)[3:] == ("excluded", "own_transfer")

        wallet = added.json()
        archived = client.put(f"/accounts/{wallet['id']}", json={**wallet, "status": "archived"})
        assert archived.status_code == 200, archived.text
        assert state(asha.id, topup)[3:] == ("spend", None)


def test_a_wallet_is_found_by_its_nickname_or_its_own_rows(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    with signed_in(asha.email) as client:
        added = client.post(
            "/accounts",
            json={
                "bank": "Emirates NBD",
                "country": "AE",
                "type": "wallet",
                "currency": "AED",
                "nickname": "Payit",
            },
        )
        assert added.status_code == 201, added.text
    other, named = book.statement(
        current,
        [
            ("MOBIKWIK WALLET LOAD", "80.00", DEBIT, DEC),
            ("PAYIT WALLET TOPUP", "60.00", DEBIT, DEC),
        ],
    )
    assert state(asha.id, other)[3:] == ("spend", None)  # another wallet
    assert state(asha.id, named)[3:] == ("excluded", "own_transfer")


def test_a_top_up_credited_in_the_wallets_own_statement_is_not_a_refund() -> None:
    row = Transaction(txn_type="wallet_topup", direction="credit", amount=D("60.00"))
    assert status_of(row, reversed_=False) == (SpendStatus.REFUND, None)
    assert status_of(row, reversed_=False, own_wallet=True) == (
        SpendStatus.EXCLUDED,
        ExcludedReason.OWN_TRANSFER,
    )

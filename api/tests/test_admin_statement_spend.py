"""Statement spend in an admin's "view as", and everything else kept from them (S-29.4, §13).

`admin_spending_ledger` holds the spend ledger's lines as the admin may see them: the same
amounts, days and categories as the user's `spend_ledger`, with the payment type only (card, bank,
wallet or cash). A transfer's cost is a fee with no invoice. In "view as" the Overview, Insights,
Recurring and Trips count statement-only spend and cash as the user sees them, while balances,
income, accounts, statements and transactions stay closed: in the database and in the API.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.admin import views
from app.admin.spending import as_app_admin
from app.config import APP_ADMIN_ROLE
from app.db import get_engine, user_session
from app.ledger import SPEND_LEDGER
from app.matching.paid_with import refresh_payment_types
from app.models import TransferPair, Trip, TripItem, User, UserRole
from app.overview import service as overview_service
from tests.helpers import make_user, signed_in
from tests.test_overview import add_invoice
from tests.test_spend_ledger import CREDIT, DEC, TODAY, Books, link, tree  # noqa: F401 - fixture

D = Decimal
# Every column the admin ledger has: nothing about the account, transaction or statement.
LEDGER_COLUMNS = [
    "kind",
    "id",
    "user_id",
    "invoice_id",
    "day",
    "aed",
    "currency",
    "amount",
    "merchant_id",
    "merchant",
    "category_id",
    "country",
    "created_at",
    "payment_type",
]
# What the story names, and every other table of the user's money that isn't spend.
CLOSED = (
    "accounts",
    "statements",
    "transactions",
    "transfer_pairs",
    "transfer_prompts",
    "document_passwords",
    "payees",
    "merchant_rules",
    "payment_links",
    "spend_ledger",
    "loans",
)


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview_service, "today", lambda *_: TODAY)


@pytest.fixture
def asha(db: Session, tree: None) -> User:  # noqa: F811
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


@pytest.fixture
def viewing(db: Session, asha: User) -> Iterator[TestClient]:
    admin = make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)
    with signed_in(admin.email) as client:
        response = client.post("/admin/view-as", json={"user_id": str(asha.id)})
        assert response.status_code == 200, response.text
        yield client


@pytest.fixture
def month(asha: User) -> dict[str, uuid.UUID]:
    """A month with a line of every kind, and rows that are never spend."""
    books = Books(asha.id)
    card = books.account("credit_card")
    current = books.account()
    inr = books.account(currency="INR", bank="HDFC Bank")
    wallet = books.account("wallet", bank="Careem Pay")
    # An invoice paid by a card charge in another currency: its FX and bank fees.
    invoice = add_invoice(asha.id, date=DEC, total="100.00", currency="USD", aed="367.25")
    charge = books.row(
        card, "372.00", foreign_amount=D("100.00"), foreign_currency="USD", merchant="Amazon"
    )
    link(asha.id, invoice, charge, "372.00")
    with user_session(asha.id) as db:
        refresh_payment_types(db, asha.id)  # as the matching engine does after a link
        db.commit()
    # Statement-only spend and a refund, on the card and from the wallet.
    rent = books.row(current, "7500.00", merchant="Dubai Holding", category_name="Home")
    meal = books.row(card, "180.00", merchant="Zuma", category_name="Dining")
    refund = books.row(card, "40.00", "refund", direction=CREDIT, merchant="Noon")
    taxi = books.row(wallet, "35.00", merchant="Careem", category_name="Fuel and transport")
    # Cash, and a cross-currency transfer between own accounts (its cost only).
    books.row(current, "500.00", "cash_withdrawal", category_name="Cash")
    sent = books.row(current, "1000.00", "own_transfer", day=dt.date(2026, 12, 4))
    received = books.row(
        inr, "22400.00", "own_transfer", direction=CREDIT, aed="985.60", day=dt.date(2026, 12, 5)
    )
    with user_session(asha.id) as db:
        db.add(
            TransferPair(
                user_id=asha.id,
                debit_txn_id=sent,
                credit_txn_id=received,
                kind="cross_currency",
                cost_aed=D("14.40"),
            )
        )
        db.commit()
    # Never spend: salary, and a card payment.
    books.row(current, "25000.00", "salary", direction=CREDIT, merchant="Employer")
    books.row(current, "2000.00", "card_payment")
    return {"invoice": invoice, "rent": rent, "meal": meal, "refund": refund, "taxi": taxi}


def admin_lines(
    db: Session, user_id: uuid.UUID
) -> list[tuple[str, uuid.UUID, Decimal, str | None]]:
    ledger = views.LEDGER.c
    with as_app_admin(db):
        rows = db.execute(
            select(ledger.kind, ledger.id, ledger.aed, ledger.payment_type).where(
                ledger.user_id == user_id
            )
        ).all()
    return sorted((k, i, a.quantize(D("0.01")), p) for k, i, a, p in rows)


# --- The view ---


def test_the_admin_ledger_has_the_users_lines(
    db: Session, asha: User, month: dict[str, uuid.UUID]
) -> None:
    ledger = SPEND_LEDGER.c
    with user_session(asha.id) as scoped:
        own = scoped.execute(
            select(
                ledger.kind,
                ledger.id,
                ledger.invoice_id,
                ledger.day,
                ledger.aed,
                ledger.currency,
                ledger.amount,
                ledger.merchant_id,
                ledger.merchant,
                ledger.category_id,
                ledger.country,
                ledger.created_at,
            )
        ).all()
    seen = views.LEDGER.c
    with as_app_admin(db):
        admin = db.execute(
            select(
                seen.kind,
                seen.id,
                seen.invoice_id,
                seen.day,
                seen.aed,
                seen.currency,
                seen.amount,
                seen.merchant_id,
                seen.merchant,
                seen.category_id,
                seen.country,
                seen.created_at,
            ).where(seen.user_id == asha.id)
        ).all()
    kinds = {row.kind for row in own}
    assert kinds == {"invoice", "fx_fee", "statement", "cash", "transfer_cost"}  # all of them
    # The same lines, but a transfer's cost is a fee with no invoice.
    expected = [("fx_fee" if row.kind == "transfer_cost" else row.kind, *row[1:]) for row in own]
    assert sorted(map(tuple, admin), key=str) == sorted(expected, key=str)


def test_each_line_shows_its_payment_type_only(
    db: Session, asha: User, month: dict[str, uuid.UUID]
) -> None:
    lines = admin_lines(db, asha.id)
    assert [k for k, *_ in lines].count("fx_fee") == 2  # the invoice's fees and the transfer's
    # A fee line carries its invoice's id, so it is checked apart.
    by_id = {
        line_id: (kind, aed, payment) for kind, line_id, aed, payment in lines if kind != "fx_fee"
    }
    fees = sorted((aed, payment) for kind, _, aed, payment in lines if kind == "fx_fee")
    assert by_id[month["invoice"]] == ("invoice", D("367.25"), "card")
    assert by_id[month["rent"]] == ("statement", D("7500.00"), "bank")
    assert by_id[month["meal"]] == ("statement", D("180.00"), "card")
    assert by_id[month["refund"]] == ("statement", D("-40.00"), "card")
    assert by_id[month["taxi"]] == ("statement", D("35.00"), "wallet")
    assert ("cash", D("500.00"), "cash") in by_id.values()
    assert fees == [(D("4.75"), "card"), (D("14.40"), "bank")]
    # Salary, the card payment and the own transfer itself are never lines.
    assert sum(aed for _, _, aed, _ in lines) == D("8561.40")


def test_the_admin_ledger_shows_only_spend_columns(clean_state: None) -> None:
    with get_engine().connect() as conn, conn.begin():
        conn.execute(text(f"SET LOCAL ROLE {APP_ADMIN_ROLE}"))
        columns = list(conn.execute(text("SELECT * FROM admin_spending_ledger LIMIT 0")).keys())
    assert columns == LEDGER_COLUMNS


def test_another_users_lines_stay_theirs(
    db: Session, asha: User, month: dict[str, uuid.UUID]
) -> None:
    ben = make_user(db, email="ben@example.com", name="Ben Thomas")
    books = Books(ben.id)
    books.row(books.account(), "90.00", merchant="Carrefour")
    assert [(k, a) for k, _, a, _ in admin_lines(db, ben.id)] == [("statement", D("90.00"))]
    assert all(line_id != ben.id for _, line_id, _, _ in admin_lines(db, asha.id))


# --- The database keeps everything else from the admin ---


@pytest.mark.parametrize("table", CLOSED)
def test_app_admin_cant_read_the_users_money(clean_state: None, table: str) -> None:
    with (
        get_engine().connect() as conn,
        conn.begin(),
        pytest.raises(ProgrammingError, match="permission denied"),
    ):
        conn.execute(text(f"SET LOCAL ROLE {APP_ADMIN_ROLE}"))
        conn.execute(text(f"SELECT 1 FROM {table} LIMIT 1"))  # noqa: S608 - fixed names


def test_app_admin_reads_only_the_admin_spending_views(clean_state: None) -> None:
    with get_engine().connect() as conn:
        readable = conn.scalars(
            text(
                "SELECT c.relname FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'v', 'm', 'p', 'f') "
                "AND has_table_privilege(:role, c.oid, 'SELECT')"
            ),
            {"role": APP_ADMIN_ROLE},
        ).all()
    assert "admin_spending_ledger" in readable
    assert all(name.startswith("admin_spending_") for name in readable), readable


# --- "View as" ---


@pytest.mark.parametrize(
    "path",
    [
        "/overview",
        "/overview?date_from=2026-12-01&country=AE",
        "/insights/merchants?date_from=2026-10-01",
        "/insights/dining?date_from=2026-12-01",
        "/recurring",
    ],
)
def test_view_as_counts_statement_spend_as_the_user_does(
    month: dict[str, uuid.UUID], asha_client: TestClient, viewing: TestClient, path: str
) -> None:
    own, seen = asha_client.get(path), viewing.get(path)
    assert own.status_code == seen.status_code == 200
    if path.startswith("/overview"):
        # A transfer's cost is a fee with no bank row for the admin (§13): only the counts behind
        # the rows (S-34.9) may differ, and never by more for the admin.
        mine, theirs = _counts(own.json()), _counts(seen.json())
        assert all(theirs[k] <= mine[k] for k in mine), (theirs, mine)
        assert _without_counts(seen.json()) == _without_counts(own.json())
        return
    assert seen.json() == own.json()


COUNTS = ("invoices", "bank_rows")


def _without_counts(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _without_counts(v) for k, v in value.items() if k not in COUNTS}
    if isinstance(value, list):
        return [_without_counts(v) for v in value]
    return value


def _counts(body: dict[str, Any]) -> dict[tuple[str, str, str], int]:
    rows = [
        *(
            ("category", r["id"] or ("cash" if r["cash_unaccounted"] else "none"), r)
            for r in body["categories"]["items"]
        ),
        *(("merchant", str(r["id"] or r["name"]), r) for r in body["merchants"]),
        *(("country", str(r["country"]), r) for r in body["countries"]),
    ]
    return {(kind, key, count): row[count] for kind, key, row in rows for count in COUNTS}


def test_view_as_overview_includes_statement_only_spend_and_cash(
    month: dict[str, uuid.UUID], viewing: TestClient
) -> None:
    body = viewing.get("/overview", params={"date_from": "2026-12-01"}).json()
    assert body["cards"]["in_range"]["aed"] == "8561.40"
    names = [c["name"] for c in body["categories"]["items"]]
    assert {"Home", "Cash (unaccounted)", "Bank and transfer fees"} <= set(names)
    recent = {r["merchant"] for r in body["recent"]}
    assert {"Dubai Holding", "Zuma"} <= recent


def test_view_as_trip_shows_statement_items(
    asha: User, month: dict[str, uuid.UUID], asha_client: TestClient, viewing: TestClient
) -> None:
    with user_session(asha.id) as db:
        trip = Trip(
            user_id=asha.id,
            name="Dubai",
            destination="Dubai",
            destination_country="AE",
            start_date=DEC,
            end_date=DEC,
        )
        db.add(trip)
        db.flush()
        db.add(TripItem(user_id=asha.id, trip_id=trip.id, txn_id=month["meal"], role="local"))
        # An invoice paid in another currency: its FX and bank fees count, as for the user.
        db.add(
            TripItem(user_id=asha.id, trip_id=trip.id, invoice_id=month["invoice"], role="local")
        )
        db.add(
            TripItem(
                user_id=asha.id, trip_id=trip.id, txn_id=month["taxi"], role="local", excluded=True
            )
        )
        db.commit()
        trip_id = trip.id
    own = asha_client.get(f"/trips/{trip_id}").json()
    seen = viewing.get(f"/trips/{trip_id}").json()
    assert len(own["items"]) == 3
    assert len(seen["items"]) == 2  # not the one taken out
    assert "Careem" not in {i["merchant"] for i in seen["items"]}
    assert seen["trip"]["total"] == own["trip"]["total"]
    assert own["trip"]["total"]["aed"] == "552.00"  # 372.00 charged for the invoice, 180.00 meal


@pytest.mark.parametrize(
    "path",
    [
        "/accounts",
        "/accounts/summary",
        "/accounts/paid-from",
        "/accounts/coverage",
        "/transactions",
        "/payees",
        "/passwords",
        f"/statements/{uuid.uuid4()}",
    ],
)
def test_view_as_refuses_balances_accounts_and_statements(
    month: dict[str, uuid.UUID], viewing: TestClient, path: str
) -> None:
    response = viewing.get(path)
    assert response.status_code == 403, (path, response.text)


def test_view_as_refuses_a_transaction(month: dict[str, uuid.UUID], viewing: TestClient) -> None:
    assert viewing.get(f"/transactions/{month['rent']}").status_code == 403

"""The Recurring tab's API (S-21.1): monthly consumables spend, next month's estimate, top recurring
products, isolation and "view as". Rows are inserted directly; no pipeline or AI service is
involved. The last tests seed the demo data and check the numbers against plain SQL.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app import demo
from app.db import user_session
from app.main import app
from app.models import Document, DocumentStatus, Invoice, LineItem, PurchaseNature, User
from app.overview import service as overview
from tests.helpers import make_user, signed_in
from tests.test_demo import TODAY as DEMO_TODAY
from tests.test_demo import categories as categories
from tests.test_recurring import detect, product
from tests.test_view_as import (  # noqa: F401 - fixtures
    _CTES,
    _RELATION,
    admin,
    admin_client,
    inr_display,
    statements,
)

TODAY = dt.date(2026, 12, 15)
C = PurchaseNature.CONSUMABLE
D = PurchaseNature.DURABLE

Line = tuple[str, PurchaseNature | None, uuid.UUID | None]  # line total, purchase type, product


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview, "today", lambda: TODAY)


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def bill(
    user_id: uuid.UUID,
    on: dt.date,
    lines: list[Line],
    *,
    total: str | None = None,
    status: DocumentStatus = DocumentStatus.PROCESSED,
    counts: bool = True,
    converted: bool = True,
) -> None:
    """One AED invoice dated `on`; its total defaults to the sum of its lines."""
    amount = Decimal(total) if total else sum((Decimal(t) for t, _, _ in lines), Decimal(0))
    with user_session(user_id) as db:
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename="bill.pdf",
            mime="application/pdf",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status=status,
        )
        db.add(document)
        db.flush()
        invoice = Invoice(
            user_id=user_id,
            document_id=document.id,
            date=on,
            country="AE",
            currency="AED",
            grand_total=amount,
            grand_total_aed=amount if converted else None,
            fx_rate=Decimal(1),
            counts_in_totals=counts,
        )
        db.add(invoice)
        db.flush()
        for line_no, (line_total, nature, product_id) in enumerate(lines, start=1):
            db.add(
                LineItem(
                    user_id=user_id,
                    invoice_id=invoice.id,
                    line_no=line_no,
                    description_raw=f"item {line_no}",
                    line_total=Decimal(line_total),
                    purchase_nature=nature.value if nature else None,
                    product_id=product_id,
                )
            )
        db.commit()


def months(body: dict[str, Any]) -> dict[str, Decimal]:
    return {m["month"]: Decimal(m["amount"]["aed"]) for m in body["months"]}


# --- Monthly consumables spend -----------------------------------------------------------------


def test_twelve_months_ending_this_month_zero_filled(client: TestClient, asha: User) -> None:
    bill(asha.id, dt.date(2026, 12, 2), [("40.00", C, None)])
    body = client.get("/recurring").json()
    assert [m["month"] for m in body["months"]] == [
        f"{y}-{m:02d}-01" for y, m in [(2026, n) for n in range(1, 13)]
    ]
    assert [m["partial"] for m in body["months"]] == [False] * 11 + [True]
    assert months(body)["2026-12-01"] == Decimal("40.00")
    assert sum(months(body).values()) == Decimal("40.00")
    assert body["display_currency"] == "AED"


def test_only_consumable_lines_count_with_tax_shared_out(client: TestClient, asha: User) -> None:
    # 30 of consumables and 70 of a durable, with 10 of tax: the consumables carry 33.
    bill(asha.id, dt.date(2026, 11, 5), [("30.00", C, None), ("70.00", D, None)], total="110.00")
    # A negative line (a discount) is left out of the split, as on the Overview.
    bill(asha.id, dt.date(2026, 11, 6), [("50.00", C, None), ("-5.00", None, None)], total="45.00")
    # No purchase type yet: not a consumable.
    bill(asha.id, dt.date(2026, 11, 7), [("20.00", None, None)])
    assert months(client.get("/recurring").json())["2026-11-01"] == Decimal("78.00")


def test_only_counted_invoices_count(client: TestClient, asha: User) -> None:
    on = dt.date(2026, 11, 10)
    bill(asha.id, on, [("10.00", C, None)])
    bill(asha.id, on, [("100.00", C, None)], status=DocumentStatus.FAILED)
    bill(asha.id, on, [("200.00", C, None)], counts=False)  # a replaced order screenshot
    bill(asha.id, on, [("300.00", C, None)], converted=False)  # no AED rate yet
    bill(asha.id, dt.date(2025, 12, 31), [("400.00", C, None)])  # before the chart
    assert months(client.get("/recurring").json())["2026-11-01"] == Decimal("10.00")


# --- Next month's estimate ---------------------------------------------------------------------


def test_estimate_is_the_average_of_the_last_three_complete_months(
    client: TestClient, asha: User
) -> None:
    for month, amount in [(8, "999.00"), (9, "300.00"), (10, "330.00"), (11, "360.00")]:
        bill(asha.id, dt.date(2026, month, 10), [(amount, C, None)])
    bill(asha.id, dt.date(2026, 12, 1), [("5000.00", C, None)])  # this month: not complete
    estimate = client.get("/recurring").json()["estimate"]
    assert estimate["month"] == "2027-01-01"
    assert estimate["based_on"] == ["2026-09-01", "2026-10-01", "2026-11-01"]
    assert Decimal(estimate["amount"]["aed"]) == Decimal("330.00")


def test_a_quiet_month_inside_the_history_counts_as_zero(client: TestClient, asha: User) -> None:
    bill(asha.id, dt.date(2026, 6, 1), [("1.00", C, None)])  # history starts long before
    bill(asha.id, dt.date(2026, 9, 10), [("300.00", C, None)])
    bill(asha.id, dt.date(2026, 11, 10), [("100.00", C, None)])
    estimate = client.get("/recurring").json()["estimate"]
    assert len(estimate["based_on"]) == 3
    assert Decimal(estimate["amount"]["aed"]) == Decimal("133.33")


def test_a_new_user_is_averaged_over_their_months_only(client: TestClient, asha: User) -> None:
    bill(asha.id, dt.date(2026, 10, 20), [("100.00", C, None)])
    bill(asha.id, dt.date(2026, 11, 10), [("200.00", C, None)])
    estimate = client.get("/recurring").json()["estimate"]
    assert estimate["based_on"] == ["2026-10-01", "2026-11-01"]
    assert Decimal(estimate["amount"]["aed"]) == Decimal("150.00")


def test_no_estimate_without_a_complete_month(client: TestClient, asha: User) -> None:
    assert client.get("/recurring").json()["estimate"] is None
    bill(asha.id, dt.date(2026, 12, 3), [("10.00", C, None)])
    assert client.get("/recurring").json()["estimate"] is None


# --- Recurring products ------------------------------------------------------------------------


def every(start: dt.date, gap: int, until: dt.date) -> list[dt.date]:
    days = []
    while start <= until:
        days.append(start)
        start += dt.timedelta(days=gap)
    return days


def test_products_show_how_often_and_monthly_cost(client: TestClient, asha: User) -> None:
    milk, bread, water = product("Milk"), product("Bread"), product("Water")
    for day in every(dt.date(2026, 9, 1), 3, TODAY):  # 10 a time, about every 3 days
        bill(asha.id, day, [("10.00", C, milk), ("4.00", C, bread)])
    for day in every(dt.date(2026, 12, 1), 4, TODAY):  # only started this month
        bill(asha.id, day, [("6.00", C, water)])
    detect(asha.id)

    products = client.get("/recurring").json()["products"]
    assert [p["name"] for p in products] == ["Milk", "Bread", "Water"]
    by_name = {p["name"]: p for p in products}
    # 10 trips in September, 11 in October (1st to 31st), 10 in November: 31 trips / 3 months.
    assert Decimal(by_name["Milk"]["monthly"]["aed"]) == Decimal("103.33")
    assert Decimal(by_name["Bread"]["monthly"]["aed"]) == Decimal("41.33")
    assert Decimal(by_name["Milk"]["avg_gap_days"]) == Decimal("3.00")
    assert by_name["Milk"]["purchases"] == len(every(dt.date(2026, 9, 1), 3, TODAY))
    assert by_name["Milk"]["last_bought_on"] == "2026-12-15"
    assert by_name["Water"]["monthly"] is None


def test_monthly_cost_counts_months_since_first_bought(client: TestClient, asha: User) -> None:
    eggs = product("Eggs")
    for day in every(dt.date(2026, 11, 1), 7, TODAY):
        bill(asha.id, day, [("21.00", C, eggs)])
    detect(asha.id)
    (eggs_row,) = client.get("/recurring").json()["products"]
    # November only: 5 weekly purchases of 21.
    assert Decimal(eggs_row["monthly"]["aed"]) == Decimal("105.00")


def test_top_ten_products_by_monthly_cost(client: TestClient, asha: User) -> None:
    ids = [product(f"Item {n:02d}") for n in range(12)]
    for day in every(dt.date(2026, 10, 1), 5, dt.date(2026, 11, 30)):
        bill(asha.id, day, [(f"{n + 1}.00", C, pid) for n, pid in enumerate(ids)])
    detect(asha.id)
    names = [p["name"] for p in client.get("/recurring").json()["products"]]
    assert names == [f"Item {n:02d}" for n in range(11, 1, -1)]


# --- Isolation and view-as ---------------------------------------------------------------------


def test_another_users_spend_never_shows(client: TestClient, asha: User, db: Session) -> None:
    bob = make_user(db, email="bob@example.com", name="Bob")
    milk = product("Milk")
    for day in every(dt.date(2026, 9, 1), 3, TODAY):
        bill(bob.id, day, [("10.00", C, milk)])
    detect(bob.id)
    body = client.get("/recurring").json()
    assert sum(months(body).values()) == 0
    assert body["estimate"] is None
    assert body["products"] == []


def test_signed_out() -> None:
    with TestClient(app) as anonymous:
        assert anonymous.get("/recurring").status_code == 401


@pytest.fixture
def history(asha: User) -> None:
    milk, rice = product("Milk"), product("Rice")
    for day in every(dt.date(2026, 7, 1), 3, TODAY):
        bill(asha.id, day, [("10.00", C, milk), ("35.00", D, None)], total="47.25")
    for day in every(dt.date(2026, 8, 3), 14, TODAY):
        bill(asha.id, day, [("62.50", C, rice)])
    detect(asha.id)


@pytest.fixture
def viewing(admin_client: TestClient, asha: User) -> TestClient:  # noqa: F811
    response = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert response.status_code == 200, response.text
    return admin_client


def test_view_as_matches_the_users_own(
    history: None,
    inr_display: None,  # noqa: F811
    client: TestClient,
    viewing: TestClient,
    statements: list[str],  # noqa: F811
) -> None:
    own = client.get("/recurring")
    statements.clear()
    seen = viewing.get("/recurring")
    assert own.status_code == seen.status_code == 200
    assert seen.json() == own.json()
    body = own.json()
    assert body["display_currency"] == "INR"
    assert body["estimate"]["amount"]["display"] is not None
    assert len(body["products"]) == 2

    read = {name for s in statements for name in _RELATION.findall(s)}
    outside = read - _CTES - {"users"}
    assert outside and all(name.startswith("admin_spending_") for name in outside), outside


# --- Demo data (acceptance) --------------------------------------------------------------------

DEMO_PASSWORD = "demo password for tests"  # noqa: S105 - test value
CONSUMABLES_SQL = """
    WITH spend AS (
        SELECT i.id, i.grand_total_aed,
               coalesce(i.date, (d.created_at AT TIME ZONE 'UTC')::date) AS day
        FROM invoices i JOIN documents d ON d.id = i.document_id
        JOIN users u ON u.id = i.user_id
        WHERE u.email = :email AND d.status IN ('processed', 'needs_review')
          AND i.counts_in_totals AND i.grand_total_aed IS NOT NULL
    ),
    lines AS (
        SELECT invoice_id, purchase_nature, line_total,
               sum(line_total) OVER (PARTITION BY invoice_id) AS lines_total
        FROM line_items WHERE line_total > 0
    )
    SELECT date_trunc('month', s.day)::date AS month,
           round(sum(s.grand_total_aed * l.line_total / l.lines_total), 2)
    FROM spend s JOIN lines l ON l.invoice_id = s.id
    WHERE l.purchase_nature = 'consumable' AND s.day BETWEEN :start AND :end
    GROUP BY 1
"""
# The same split, for lines in the Groceries category or one under it.
GROCERIES_SQL = CONSUMABLES_SQL.replace(
    "SELECT invoice_id, purchase_nature, line_total,",
    "SELECT invoice_id, purchase_nature, line_total, category_id,",
).replace(
    "WHERE l.purchase_nature = 'consumable'",
    "JOIN categories c ON c.id = l.category_id "
    "LEFT JOIN categories p ON p.id = c.parent_id "
    "WHERE coalesce(p.name, c.name) = 'Groceries'",
)


def test_demo_grocery_spend_is_stable_and_the_estimate_sensible(
    db: Session,
    owner_engine: Engine,
    categories: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(overview, "today", lambda: DEMO_TODAY)
    demo.seed_demo(db, DEMO_PASSWORD, DEMO_TODAY)
    for spec in demo.DEMO_USERS:
        with signed_in(spec.email, DEMO_PASSWORD) as c:
            body = c.get("/recurring").json()

        with owner_engine.connect() as conn:
            expected: dict[dt.date, Decimal] = dict(
                conn.execute(
                    text(CONSUMABLES_SQL),
                    {"email": spec.email, "start": dt.date(2026, 1, 1), "end": DEMO_TODAY},
                ).all()
            )
        got = {dt.date.fromisoformat(k): v for k, v in months(body).items() if v}
        assert got == expected

        # Stable (S-21.1 acceptance: "a stable monthly grocery figure"): each complete month's
        # groceries at home within 30% of their average. Fuel, the pharmacy and accessories come in
        # fewer, larger purchases, so the consumables figure moves more from month to month.
        with owner_engine.connect() as conn:
            groceries: dict[dt.date, Decimal] = dict(
                conn.execute(
                    text(GROCERIES_SQL),
                    {
                        "email": spec.email,
                        "start": dt.date(2026, 1, 1),
                        "end": DEMO_TODAY.replace(day=1) - dt.timedelta(days=1),
                    },
                ).all()
            )
        assert len(groceries) == 11, sorted(groceries)
        # Months with a trip away are left out: no groceries are bought while away (S-22.3).
        away = {
            (first + dt.timedelta(days=n)).replace(day=1)
            for trip, first in demo.trip_days(demo.TRIPS[spec.home], DEMO_TODAY)
            for n in range(trip.length)
        }
        at_home = {m: v for m, v in groceries.items() if m not in away}
        assert len(at_home) >= 8, sorted(at_home)
        grocery_average = sum(at_home.values(), Decimal(0)) / len(at_home)
        assert all(
            abs(m - grocery_average) <= grocery_average * Decimal("0.3") for m in at_home.values()
        ), at_home
        complete = [Decimal(m["amount"]["aed"]) for m in body["months"] if not m["partial"]]
        average = sum(complete, Decimal(0)) / len(complete)
        # Sensible: the estimate is the last 3 months' average, near the yearly average.
        estimate = Decimal(body["estimate"]["amount"]["aed"])
        last3 = complete[-3:]
        assert estimate == (sum(last3, Decimal(0)) / 3).quantize(Decimal("0.01"))
        assert abs(estimate - average) <= average * Decimal("0.2")
        names = [p["name"].casefold() for p in body["products"]]
        assert any("milk" in n for n in names)
        assert all(p["monthly"] and Decimal(p["monthly"]["aed"]) > 0 for p in body["products"])

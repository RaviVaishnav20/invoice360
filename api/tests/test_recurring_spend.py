"""The Recurring tab's API (S-21.1, S-34.16): headline numbers, spend per category and month, the
products bought often, isolation and "view as". Rows are inserted directly; no pipeline or AI
service is involved. The last test seeds the demo data and checks the numbers against plain SQL.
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
from app.products import recurring
from app.registry.admin import system_session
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

# line total, purchase type, product; then optionally the category and (quantity, unit)
Line = (
    tuple[str, PurchaseNature | None, uuid.UUID | None]
    | tuple[
        str,
        PurchaseNature | None,
        uuid.UUID | None,
        uuid.UUID | None,
        tuple[str, str | None] | None,
    ]
)


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview, "today", lambda *_: TODAY)
    monkeypatch.setattr(recurring, "utc_today", lambda: TODAY)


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
    amount = Decimal(total) if total else sum((Decimal(line[0]) for line in lines), Decimal(0))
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
        for line_no, line in enumerate(lines, start=1):
            line_total, nature, product_id = line[:3]
            category_id, measure = (line[3], line[4]) if len(line) == 5 else (None, None)
            db.add(
                LineItem(
                    user_id=user_id,
                    invoice_id=invoice.id,
                    line_no=line_no,
                    description_raw=f"item {line_no}",
                    line_total=Decimal(line_total),
                    purchase_nature=nature.value if nature else None,
                    product_id=product_id,
                    category_id=category_id,
                    qty=Decimal(measure[0]) if measure else None,
                    unit=measure[1] if measure else None,
                )
            )
        db.commit()


def every(start: dt.date, gap: int, until: dt.date) -> list[dt.date]:
    days = []
    while start <= until:
        days.append(start)
        start += dt.timedelta(days=gap)
    return days


def category(name: str) -> uuid.UUID:
    with system_session() as db:
        found: uuid.UUID = db.execute(
            text("SELECT id FROM categories WHERE name = :n"), {"n": name}
        ).scalar_one()
        return found


def get(client: TestClient) -> dict[str, Any]:
    response = client.get("/recurring")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def aed(amount: dict[str, Any] | None) -> Decimal | None:
    return None if amount is None else Decimal(amount["aed"])


# --- The window and the headline numbers -------------------------------------------------------


def test_six_months_ending_this_month(client: TestClient) -> None:
    body = get(client)
    assert body["months"] == [f"2026-{m:02d}-01" for m in range(7, 13)]
    assert body["display_currency"] == "AED"
    assert body["headline"] == {
        "this_month": {"aed": "0.00", "display": "0.00"},
        "average_month": None,
        "share": None,
    }
    assert body["categories"] == body["products"] == []


def test_headline_numbers(client: TestClient, asha: User) -> None:
    milk = product("Milk")
    for on in (dt.date(2026, 10, 5), dt.date(2026, 11, 5), dt.date(2026, 12, 5)):
        bill(asha.id, on, [("10.00", C, milk)])
    bill(asha.id, dt.date(2026, 11, 10), [("170.00", D, None)])  # a TV: spending, not recurring
    bill(asha.id, dt.date(2026, 6, 30), [("500.00", D, None)])  # before the window
    detect(asha.id)

    head = get(client)["headline"]
    assert aed(head["this_month"]) == Decimal("10.00")
    # October and November are complete; July to September came before the first purchase.
    assert aed(head["average_month"]) == Decimal("10.00")
    assert Decimal(head["share"]) == Decimal("15.0")  # 30 of 200


def test_tax_is_shared_out_and_only_counted_invoices_count(client: TestClient, asha: User) -> None:
    milk = product("Milk")
    days = (dt.date(2026, 12, 1), dt.date(2026, 12, 2), dt.date(2026, 12, 3))
    # 30 of milk and 70 of a durable, with 10 of tax: the milk carries 33.
    bill(asha.id, days[0], [("30.00", C, milk), ("70.00", D, None)], total="110.00")
    bill(asha.id, days[1], [("10.00", C, milk), ("-5.00", None, None)], total="5.00")
    bill(asha.id, days[2], [("10.00", C, milk)])
    bill(asha.id, days[2], [("100.00", C, milk)], status=DocumentStatus.FAILED)
    bill(asha.id, days[2], [("200.00", C, milk)], counts=False)  # a replaced order screenshot
    bill(asha.id, days[2], [("300.00", C, milk)], converted=False)  # no AED rate yet
    detect(asha.id)

    body = get(client)
    # 33 + 5 (a negative line is left out of the split: the milk carries the whole 5) + 10.
    assert aed(body["headline"]["this_month"]) == Decimal("48.00")
    (milk_row,) = body["products"]
    assert aed(milk_row["spent"]) == Decimal("48.00")


# --- Bought often ------------------------------------------------------------------------------


def test_bought_often_at_any_gaps_with_a_rhythm_only_when_steady(
    client: TestClient, asha: User
) -> None:
    tomato, milk, tv = product("Tomato"), product("Milk"), product("TV")
    for on in (dt.date(2026, 7, 2), dt.date(2026, 7, 4), dt.date(2026, 9, 20), TODAY):
        bill(asha.id, on, [("8.00", C, tomato)])
    for on in every(dt.date(2026, 11, 1), 7, TODAY):
        bill(asha.id, on, [("12.00", C, milk)])
    bill(asha.id, dt.date(2026, 8, 1), [("1500.00", D, tv)])
    detect(asha.id)

    products = {p["name"]: p for p in get(client)["products"]}
    assert set(products) == {"Tomato", "Milk"}  # bought once: not often
    tomato_row, milk_row = products["Tomato"], products["Milk"]
    assert (tomato_row["purchases"], tomato_row["last_bought_on"]) == (4, "2026-12-15")
    assert tomato_row["avg_gap_days"] is tomato_row["next_due_on"] is None
    assert milk_row["purchases"] == 7
    assert Decimal(milk_row["avg_gap_days"]) == Decimal("7.00")
    assert milk_row["next_due_on"] == "2026-12-20"
    assert milk_row["last_bought_on"] == "2026-12-13"


def test_quantity_and_average_price(client: TestClient, asha: User) -> None:
    tomato, diapers = product("Tomato"), product("Diapers")
    days = (dt.date(2026, 11, 1), dt.date(2026, 11, 15), dt.date(2026, 12, 1))
    for on, kg in zip(days, ("0.5", "1.5", "500"), strict=True):
        unit = "g" if kg == "500" else "kg"
        bill(
            asha.id,
            on,
            [("6.00", C, tomato, None, (kg, unit)), ("90.00", C, diapers, None, ("2", None))],
        )
    detect(asha.id)

    products = {p["name"]: p for p in get(client)["products"]}
    t, d = products["Tomato"], products["Diapers"]
    assert (Decimal(t["quantity"]), t["price_unit"]) == (Decimal("2.5"), "kg")
    assert aed(t["spent"]) == Decimal("18.00")
    assert aed(t["average_price"]) == Decimal("7.20")  # 18 for 2.5 kg
    assert (Decimal(d["quantity"]), d["price_unit"]) == (Decimal("6"), None)
    assert aed(d["average_price"]) == Decimal("45.00")  # per pack
    assert [p["name"] for p in get(client)["products"]] == ["Diapers", "Tomato"]  # most spent


# --- By category -------------------------------------------------------------------------------


def test_category_sums_match_the_line_items(
    client: TestClient, asha: User, categories: None
) -> None:
    groceries, dairy, produce = category("Groceries"), category("Dairy"), category("Produce")
    milk, tomato, rice, soap = product("Milk"), product("Tomato"), product("Rice"), product("Soap")
    days = (dt.date(2026, 10, 3), dt.date(2026, 11, 3), dt.date(2026, 12, 3))
    for on in days:
        bill(
            asha.id,
            on,
            [
                ("10.00", C, milk, dairy, ("2", None)),
                ("6.00", C, tomato, produce, ("1.2", "kg")),
                ("40.00", C, rice, groceries, None),
                ("5.00", C, soap, None, None),
                ("99.00", D, None, groceries, None),  # not a product bought often
            ],
        )
    detect(asha.id)

    rows = {(c["parent_id"], c["id"]): c for c in get(client)["categories"]}
    g, d, p, r = str(groceries), str(dairy), str(produce), None
    assert set(rows) == {(None, g), (None, r), (g, d), (g, p), (g, g)}
    assert [c["id"] for c in get(client)["categories"]][:2] == [g, None]  # top level first
    expected = {
        (None, g): ("168.00", "12"),  # 3 x (10 + 6 + 40); 2 + 1 + 1 items a time
        (None, r): ("15.00", "3"),
        (g, d): ("30.00", "6"),
        (g, p): ("18.00", "3"),  # a weighed line counts as one item
        (g, g): ("120.00", "3"),  # rice sits on Groceries itself
    }
    for key, (total, items) in expected.items():
        assert (aed(rows[key]["total"]), Decimal(rows[key]["items"])) == (
            Decimal(total),
            Decimal(items),
        ), key
        months = [aed(m) for m in rows[key]["months"]]
        assert months[:3] == [Decimal("0.00")] * 3
        assert sum(m for m in months if m is not None) == Decimal(total)
    assert rows[(None, g)]["name"] == "Groceries"
    assert rows[(None, r)]["name"] is None

    products = {x["name"]: x for x in get(client)["products"]}
    assert (products["Milk"]["category_id"], products["Milk"]["top_category_id"]) == (d, g)
    assert (products["Rice"]["category_id"], products["Rice"]["top_category_id"]) == (g, g)
    assert products["Soap"]["category_id"] is products["Soap"]["top_category_id"] is None


# --- Isolation and view-as ---------------------------------------------------------------------


def test_another_users_spend_never_shows(client: TestClient, asha: User, db: Session) -> None:
    bob = make_user(db, email="bob@example.com", name="Bob")
    milk = product("Milk")
    for day in every(dt.date(2026, 9, 1), 3, TODAY):
        bill(bob.id, day, [("10.00", C, milk)])
    detect(bob.id)
    body = get(client)
    assert aed(body["headline"]["this_month"]) == Decimal("0.00")
    assert body["headline"]["average_month"] is None
    assert body["categories"] == body["products"] == []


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
    assert body["headline"]["this_month"]["display"] is not None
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
# Products bought often, per top-level category (the demo tree is two levels deep).
BOUGHT_OFTEN_SQL = (
    CONSUMABLES_SQL.replace(
        "SELECT invoice_id, purchase_nature, line_total,",
        "SELECT invoice_id, purchase_nature, line_total, category_id, product_id,",
    )
    .replace(
        "SELECT date_trunc('month', s.day)::date AS month,",
        "SELECT coalesce(p.name, c.name) AS category,",
    )
    .replace(
        "WHERE l.purchase_nature = 'consumable'",
        "LEFT JOIN categories c ON c.id = l.category_id "
        "LEFT JOIN categories p ON p.id = c.parent_id "
        "WHERE l.product_id IN (SELECT r.product_id FROM recurring_products r "
        "JOIN users ru ON ru.id = r.user_id WHERE ru.email = :email)",
    )
)


def test_demo_bought_often_matches_the_line_items(
    db: Session,
    owner_engine: Engine,
    categories: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(overview, "today", lambda *_: DEMO_TODAY)
    monkeypatch.setattr(recurring, "utc_today", lambda: DEMO_TODAY)
    demo.seed_demo(db, DEMO_PASSWORD, DEMO_TODAY)
    for spec in demo.DEMO_USERS:
        with signed_in(spec.email, DEMO_PASSWORD) as c:
            body = get(c)

        start = dt.date.fromisoformat(body["months"][0])
        with owner_engine.connect() as conn:
            expected: dict[str | None, Decimal] = dict(
                conn.execute(
                    text(BOUGHT_OFTEN_SQL),
                    {"email": spec.email, "start": start, "end": DEMO_TODAY},
                ).all()
            )
        top = {c["name"]: aed(c["total"]) for c in body["categories"] if c["parent_id"] is None}
        assert top == expected
        assert sum(aed(p["spent"]) or 0 for p in body["products"]) == sum(expected.values())

        head = body["headline"]
        assert aed(head["this_month"]) and aed(head["average_month"])
        assert Decimal("0") < Decimal(head["share"]) < Decimal("100")
        names = [p["name"].casefold() for p in body["products"]]
        assert any("milk" in n for n in names)
        if spec.home == "AE":
            assert any("tomato" in n for n in names)
        assert any(p["next_due_on"] for p in body["products"])  # milk has a steady rhythm
        assert any(p["next_due_on"] is None for p in body["products"])  # bought now and then

        # Groceries at home are stable from month to month (S-21.1 acceptance). Months with a
        # trip away are left out: no groceries are bought while away (S-22.3).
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

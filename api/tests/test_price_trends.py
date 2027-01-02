"""A product's price per L, kg or piece and its store ranking (S-21.2): units, one point per
invoice, the 90-day window, the weighted ranking, isolation and "view as". Rows are inserted
directly; no pipeline or AI service is involved. The last test seeds the demo data: milk has a
price line and a store ranking.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import demo
from app.db import user_session
from app.main import app
from app.models import Document, DocumentStatus, Invoice, LineItem, Merchant, Product, User
from app.overview import service as overview
from app.recurring.prices import quantity
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in
from tests.test_demo import TODAY as DEMO_TODAY
from tests.test_demo import categories as categories
from tests.test_view_as import (  # noqa: F401 - fixtures
    _CTES,
    _RELATION,
    admin,
    admin_client,
    inr_display,
    statements,
)

TODAY = dt.date(2026, 12, 15)


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview, "today", lambda *_: TODAY)


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def product(name: str, unit: str | None = "L") -> uuid.UUID:
    with system_session() as db:
        row = Product(key=name.casefold(), name=name, unit=unit)
        db.add(row)
        db.commit()
        return row.id


def store(db: Session, name: str) -> uuid.UUID:
    row = Merchant(name=name, normalised_name=name.lower(), country="AE")
    db.add(row)
    db.commit()
    return row.id


def line(
    product_id: uuid.UUID | None,
    total: str,
    *,
    qty: str | None = "1",
    unit: str | None = None,
    pack: tuple[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "product_id": product_id,
        "line_total": Decimal(total),
        "qty": Decimal(qty) if qty is not None else None,
        "unit": unit,
        "pack_size": Decimal(pack[0]) if pack else None,
        "pack_unit": pack[1] if pack else None,
    }


def bill(
    user_id: uuid.UUID,
    on: dt.date,
    merchant_id: uuid.UUID | None,
    lines: list[dict[str, Any]],
    *,
    total: str | None = None,
    counts: bool = True,
) -> uuid.UUID:
    """One AED invoice dated `on`; its total defaults to the sum of its lines."""
    amount = Decimal(total) if total else sum((x["line_total"] for x in lines), Decimal(0))
    with user_session(user_id) as db:
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename="bill.pdf",
            mime="application/pdf",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status=DocumentStatus.PROCESSED,
        )
        db.add(document)
        db.flush()
        invoice = Invoice(
            user_id=user_id,
            document_id=document.id,
            merchant_id=merchant_id,
            date=on,
            country="AE",
            currency="AED",
            grand_total=amount,
            grand_total_aed=amount,
            fx_rate=Decimal(1),
            counts_in_totals=counts,
        )
        db.add(invoice)
        db.flush()
        for line_no, fields in enumerate(lines, start=1):
            db.add(
                LineItem(
                    user_id=user_id,
                    invoice_id=invoice.id,
                    line_no=line_no,
                    description_raw=f"item {line_no}",
                    **fields,
                )
            )
        db.commit()
        return invoice.id


def prices(c: TestClient, product_id: uuid.UUID) -> dict[str, Any]:
    response = c.get(f"/recurring/products/{product_id}/prices")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def unit_prices(body: dict[str, Any]) -> list[tuple[str, Decimal]]:
    return [(p["date"], Decimal(p["unit_price"]["aed"])) for p in body["points"]]


# --- How much a line bought --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("qty", "unit", "pack_size", "pack_unit", "expected"),
    [
        ("2", None, "2", "L", (Decimal(4), "L")),  # 2 x Almarai 2L
        ("1", "pcs", "1.2", "L", (Decimal("1.2"), "L")),  # 6 x 200ml: the pack size wins
        ("1.250", "kg", None, None, (Decimal("1.250"), "kg")),  # weighed bananas
        ("750", "g", None, None, (Decimal("0.750"), "kg")),
        ("500", "ml", None, None, (Decimal("0.500"), "L")),
        ("3", None, None, None, (Decimal(3), "pcs")),  # no size: pieces
        ("2", "box", None, None, (Decimal(2), "pcs")),
        (None, None, "30", "pcs", (Decimal(30), "pcs")),  # no quantity printed: one
        ("0", None, "1", "L", None),
    ],
)
def test_quantity_in_a_base_unit(
    qty: str | None,
    unit: str | None,
    pack_size: str | None,
    pack_unit: str | None,
    expected: tuple[Decimal, str] | None,
) -> None:
    got = quantity(
        Decimal(qty) if qty is not None else None,
        unit,
        Decimal(pack_size) if pack_size is not None else None,
        pack_unit,
    )
    assert got == expected


# --- Price points ------------------------------------------------------------------------------


def test_price_per_litre_across_pack_sizes(client: TestClient, asha: User, db: Session) -> None:
    milk, shop = product("Milk"), store(db, "Carrefour")
    bill(asha.id, dt.date(2026, 11, 1), shop, [line(milk, "12.00", pack=("2", "L"))])
    bill(asha.id, dt.date(2026, 11, 8), shop, [line(milk, "7.00", pack=("1", "L"))])
    bill(asha.id, dt.date(2026, 11, 15), shop, [line(milk, "26.00", qty="2", pack=("2", "L"))])
    body = prices(client, milk)
    assert body["name"] == "Milk"
    assert body["unit"] == "L"
    assert body["display_currency"] == "AED"
    assert unit_prices(body) == [
        ("2026-11-01", Decimal("6.00")),
        ("2026-11-08", Decimal("7.00")),
        ("2026-11-15", Decimal("6.50")),
    ]
    assert [Decimal(p["quantity"]) for p in body["points"]] == [2, 1, 4]
    assert {p["merchant"] for p in body["points"]} == {"Carrefour"}


def test_one_point_per_invoice_with_tax_shared_out(
    client: TestClient, asha: User, db: Session
) -> None:
    milk, bread = product("Milk"), product("Bread", "pcs")
    # Two milk lines (1 L and 2 L) and bread; 5% VAT on 40: milk carries 31.50 for 3 L.
    bill(
        asha.id,
        dt.date(2026, 12, 1),
        store(db, "Lulu"),
        [
            line(milk, "10.00", pack=("1", "L")),
            line(milk, "20.00", pack=("2", "L")),
            line(bread, "10.00"),
            line(None, "-2.00"),  # a discount line: left out of the split
        ],
        total="42.00",
    )
    (point,) = prices(client, milk)["points"]
    assert Decimal(point["quantity"]) == 3
    assert Decimal(point["paid"]["aed"]) == Decimal("31.50")
    assert Decimal(point["unit_price"]["aed"]) == Decimal("10.50")


def test_lines_in_another_unit_are_left_out(client: TestClient, asha: User, db: Session) -> None:
    rice = product("Rice", "kg")
    shop = store(db, "Spinneys")
    bill(asha.id, dt.date(2026, 12, 1), shop, [line(rice, "50.00", pack=("5", "kg"))])
    bill(asha.id, dt.date(2026, 12, 2), shop, [line(rice, "8.00", qty="2")])  # pieces
    assert unit_prices(prices(client, rice)) == [("2026-12-01", Decimal("10.00"))]


def test_a_product_without_a_unit_uses_its_lines_unit(
    client: TestClient, asha: User, db: Session
) -> None:
    bananas = product("Banana", None)
    shop = store(db, "Carrefour")
    bill(asha.id, dt.date(2026, 12, 1), shop, [line(bananas, "6.00", qty="1.5", unit="kg")])
    bill(asha.id, dt.date(2026, 12, 3), shop, [line(bananas, "7.00", qty="2", unit="KG")])
    bill(asha.id, dt.date(2026, 12, 5), shop, [line(bananas, "5.00", qty="6")])  # pieces
    body = prices(client, bananas)
    assert body["unit"] == "kg"
    assert unit_prices(body) == [("2026-12-01", Decimal("4.00")), ("2026-12-03", Decimal("3.50"))]


def test_only_counted_invoices_in_the_last_12_months(
    client: TestClient, asha: User, db: Session
) -> None:
    milk, shop = product("Milk"), store(db, "Carrefour")
    bill(asha.id, dt.date(2026, 12, 10), shop, [line(milk, "6.00", pack=("1", "L"))])
    bill(asha.id, dt.date(2026, 12, 11), shop, [line(milk, "99.00", pack=("1", "L"))], counts=False)
    bill(asha.id, dt.date(2025, 12, 31), shop, [line(milk, "1.00", pack=("1", "L"))])
    bill(asha.id, dt.date(2026, 12, 16), shop, [line(milk, "2.00", pack=("1", "L"))])  # future
    assert unit_prices(prices(client, milk)) == [("2026-12-10", Decimal("6.00"))]


# --- Stores ------------------------------------------------------------------------------------


def test_stores_ranked_by_weighted_price_over_90_days(
    client: TestClient, asha: User, db: Session
) -> None:
    milk = product("Milk")
    carrefour, lulu, spinneys = store(db, "Carrefour"), store(db, "Lulu"), store(db, "Spinneys")
    # Lulu: 1 L at 8 and 4 L at 20 → 28 / 5 L = 5.60, not the plain average of 8 and 5.
    bill(asha.id, dt.date(2026, 12, 1), lulu, [line(milk, "8.00", pack=("1", "L"))])
    bill(asha.id, dt.date(2026, 12, 5), lulu, [line(milk, "20.00", qty="2", pack=("2", "L"))])
    bill(asha.id, dt.date(2026, 11, 20), carrefour, [line(milk, "12.00", pack=("2", "L"))])
    bill(asha.id, dt.date(2026, 10, 1), spinneys, [line(milk, "14.00", pack=("2", "L"))])
    # Before the 90 days (from 17 September): a price point, but not in the ranking.
    bill(asha.id, dt.date(2026, 9, 16), carrefour, [line(milk, "2.00", pack=("2", "L"))])

    body = prices(client, milk)
    assert body["stores_since"] == "2026-09-17"
    assert [
        (s["merchant"], Decimal(s["unit_price"]["aed"]), s["purchases"], s["vs_cheapest_pct"])
        for s in body["stores"]
    ] == [
        ("Lulu", Decimal("5.60"), 2, "0.0"),
        ("Carrefour", Decimal("6.00"), 1, "7.1"),
        ("Spinneys", Decimal("7.00"), 1, "25.0"),
    ]
    assert len(body["points"]) == 5


def test_an_invoice_without_a_merchant_is_its_own_store(
    client: TestClient, asha: User, db: Session
) -> None:
    milk = product("Milk")
    bill(asha.id, dt.date(2026, 12, 1), None, [line(milk, "6.00", pack=("1", "L"))])
    (row,) = prices(client, milk)["stores"]
    assert row["merchant"] is None
    assert row["merchant_id"] is None


# --- Not found, isolation and view-as ----------------------------------------------------------


def test_unknown_or_never_bought_is_404(client: TestClient, asha: User, db: Session) -> None:
    assert client.get(f"/recurring/products/{uuid.uuid4()}/prices").status_code == 404
    milk = product("Milk")
    response = client.get(f"/recurring/products/{milk}/prices")
    assert response.status_code == 404
    assert response.json() == {"detail": "Product not found."}


def test_another_users_purchases_never_show(client: TestClient, asha: User, db: Session) -> None:
    bob = make_user(db, email="bob@example.com", name="Bob")
    milk, shop = product("Milk"), store(db, "Carrefour")
    bill(bob.id, dt.date(2026, 12, 1), shop, [line(milk, "99.00", pack=("1", "L"))])
    # Never bought by Asha: as if it didn't exist.
    assert client.get(f"/recurring/products/{milk}/prices").status_code == 404
    bill(asha.id, dt.date(2026, 12, 2), shop, [line(milk, "6.00", pack=("1", "L"))])
    body = prices(client, milk)
    assert unit_prices(body) == [("2026-12-02", Decimal("6.00"))]
    assert [s["purchases"] for s in body["stores"]] == [1]


def test_signed_out() -> None:
    with TestClient(app) as anonymous:
        assert anonymous.get(f"/recurring/products/{uuid.uuid4()}/prices").status_code == 401


@pytest.fixture
def viewing(admin_client: TestClient, asha: User) -> TestClient:  # noqa: F811
    response = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert response.status_code == 200, response.text
    return admin_client


def test_view_as_matches_the_users_own(
    asha: User,
    db: Session,
    inr_display: None,  # noqa: F811
    client: TestClient,
    viewing: TestClient,
    statements: list[str],  # noqa: F811
) -> None:
    milk = product("Milk")
    lulu, spinneys = store(db, "Lulu"), store(db, "Spinneys")
    for n in range(6):
        on = dt.date(2026, 7, 1) + dt.timedelta(days=30 * n)
        shop = lulu if n % 2 else spinneys
        bill(asha.id, on, shop, [line(milk, f"{10 + n}.00", pack=("2", "L"))])

    own = prices(client, milk)
    statements.clear()
    seen = prices(viewing, milk)
    assert seen == own
    assert own["display_currency"] == "INR"
    assert all(p["unit_price"]["display"] is not None for p in own["points"])
    # In the 90 days: Lulu 13 for 2 L (29 Oct), Spinneys 14 for 2 L (28 Nov).
    assert [s["merchant"] for s in own["stores"]] == ["Lulu", "Spinneys"]

    read = {name for s in statements for name in _RELATION.findall(s)}
    outside = read - _CTES - {"users"}
    assert outside and all(name.startswith("admin_spending_") for name in outside), outside
    assert viewing.get(f"/recurring/products/{uuid.uuid4()}/prices").status_code == 404


# --- Demo data (acceptance) --------------------------------------------------------------------

DEMO_PASSWORD = "demo password for tests"  # noqa: S105 - test value


def test_demo_milk_has_a_price_line_and_a_store_ranking(
    db: Session, categories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(overview, "today", lambda *_: DEMO_TODAY)
    demo.seed_demo(db, DEMO_PASSWORD, DEMO_TODAY)
    expected_order = {
        "AE": ["Lulu Hypermarket", "Carrefour Hypermarket", "Spinneys"],
        "IN": ["DMart", "Reliance Fresh", "BigBasket"],
    }
    for spec in demo.DEMO_USERS:
        with signed_in(spec.email, DEMO_PASSWORD) as c:
            recurring = c.get("/recurring").json()["products"]
            milk = next(p for p in recurring if "milk" in p["name"].casefold())
            body = prices(c, uuid.UUID(milk["id"]))

        assert body["unit"] == "L"
        assert len(body["points"]) >= 50  # a staple on every grocery trip, for a year
        assert all(Decimal(p["unit_price"]["aed"]) > 0 for p in body["points"])
        assert [p["date"] for p in body["points"]] == sorted(p["date"] for p in body["points"])
        assert [s["merchant"] for s in body["stores"]] == expected_order[spec.home]
        assert all(s["purchases"] >= 3 for s in body["stores"])


def test_demo_store_price_levels_only_touch_groceries() -> None:
    plan = demo.build_plan(demo.DEMO_USERS[0], DEMO_TODAY)
    levels = {p.shop.name: p.shop.price_level for p in plan.purchases}
    assert {name for name, level in levels.items() if level != 1} <= {
        "Lulu Hypermarket",
        "Spinneys",
        "DMart",
        "BigBasket",
    }

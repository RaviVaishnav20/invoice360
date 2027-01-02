"""The Overview API (S-14.2): totals, trend, breakdowns, filters, alerts and isolation.

Invoices are inserted directly as rows; no pipeline or AI service is involved. The last test seeds
the demo data and checks every number against plain SQL run as app_owner.
"""

import datetime as dt
import time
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
from app.models import Category, Document, DocumentStatus, Invoice, LineItem, Merchant, User
from app.overview import service
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in
from tests.test_categories import load_migration
from tests.test_display_currency import in_inr, rates, show_in  # noqa: F401 - fixture
from tests.test_invoice_fx import MONDAY

S = DocumentStatus
TODAY = dt.date(2026, 12, 15)


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "today", lambda *_: TODAY)


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def add_category(name: str, parent: uuid.UUID | None = None) -> uuid.UUID:
    with system_session() as system:
        row = Category(parent_id=parent, name=name, default_purchase_nature="consumable")
        system.add(row)
        system.commit()
        return row.id


def add_merchant(db: Session, name: str, country: str = "AE") -> uuid.UUID:
    row = Merchant(name=name, normalised_name=name.lower(), country=country)
    db.add(row)
    db.commit()
    return row.id


def add_invoice(
    user_id: uuid.UUID,
    *,
    date: dt.date | None,
    total: str | None,
    aed: str | None = None,
    converted: bool = True,
    currency: str = "AED",
    country: str = "AE",
    merchant_id: uuid.UUID | None = None,
    status: DocumentStatus = S.PROCESSED,
    uploaded: dt.datetime | None = None,
    lines: tuple[tuple[str, uuid.UUID | None], ...] | list[tuple[str, uuid.UUID | None]] = (),
) -> uuid.UUID:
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
        if uploaded is not None:
            document.created_at = uploaded
        db.add(document)
        db.flush()
        invoice = Invoice(
            user_id=user_id,
            document_id=document.id,
            merchant_id=merchant_id,
            date=date,
            country=country,
            currency=currency,
            grand_total=Decimal(total) if total else None,
            grand_total_aed=Decimal(aed or total) if total and converted else None,
        )
        db.add(invoice)
        db.flush()
        for line_no, (line_total, category_id) in enumerate(lines, start=1):
            db.add(
                LineItem(
                    user_id=user_id,
                    invoice_id=invoice.id,
                    line_no=line_no,
                    description_raw=f"item {line_no}",
                    line_total=Decimal(line_total),
                    category_id=category_id,
                )
            )
        db.commit()
        return invoice.id


def add_near_duplicate(user_id: uuid.UUID) -> None:
    """A near-duplicate (S-17.4): a `duplicate` document with an invoice. Not counted in spend or
    in "needs review", but a possible duplicate."""
    add_invoice(user_id, date=dt.date(2026, 12, 15), total="999.00", status=S.DUPLICATE)


def add_duplicate_document(user_id: uuid.UUID) -> None:
    """An exact re-upload: certain, so not a "possible" duplicate (S-17.4)."""
    with user_session(user_id) as db:
        db.add(
            Document(
                user_id=user_id,
                source_channel="upload",
                original_filename="again.pdf",
                mime="application/pdf",
                size_bytes=1,
                sha256=uuid.uuid4().hex * 2,
                status=S.DUPLICATE,
            )
        )
        db.commit()


@pytest.fixture
def sample(db: Session, asha: User) -> dict[str, uuid.UUID]:
    groceries = add_category("Groceries")
    dairy = add_category("Dairy", groceries)
    produce = add_category("Produce", groceries)
    electronics = add_category("Electronics")
    carrefour = add_merchant(db, "Carrefour")
    sharaf = add_merchant(db, "Sharaf DG")
    bigbasket = add_merchant(db, "BigBasket", "IN")
    me = asha.id
    ids = {
        # 110 split over lines of 60/30/10 → Dairy 66, Produce 33, uncategorised 11.
        "a": add_invoice(
            me,
            date=dt.date(2026, 12, 5),
            total="110.00",
            merchant_id=carrefour,
            lines=[("60.00", dairy), ("30.00", produce), ("10.00", None)],
        ),
        # A negative (discount) line takes no share: Electronics 200.
        "b": add_invoice(
            me,
            date=dt.date(2026, 11, 10),
            total="200.00",
            merchant_id=sharaf,
            lines=[("220.00", electronics), ("-20.00", electronics)],
        ),
        # INR, no lines → uncategorised 44 AED.
        "c": add_invoice(
            me,
            date=dt.date(2026, 6, 1),
            total="1000.00",
            aed="44.00",
            currency="INR",
            country="IN",
            merchant_id=bigbasket,
        ),
        # Last year, a line on the parent itself.
        "d": add_invoice(
            me, date=dt.date(2025, 12, 20), total="50.00", lines=[("50.00", groceries)]
        ),
        # Waiting for review still counts.
        "e": add_invoice(
            me,
            date=dt.date(2026, 12, 1),
            total="30.00",
            merchant_id=carrefour,
            status=S.NEEDS_REVIEW,
            lines=[("30.00", dairy)],
        ),
        # No AED rate yet: left out, counted.
        "f": add_invoice(
            me,
            date=dt.date(2026, 12, 2),
            total="500.00",
            converted=False,
            currency="XYZ",
            country="IN",
        ),
        # Undated: counts on its upload day (UTC).
        "h": add_invoice(
            me,
            date=None,
            total="5.00",
            uploaded=dt.datetime(2026, 12, 10, 23, 30, tzinfo=dt.UTC),
        ),
    }
    add_duplicate_document(me)
    return ids | {
        "groceries": groceries,
        "dairy": dairy,
        "produce": produce,
        "electronics": electronics,
        "carrefour": carrefour,
        "sharaf": sharaf,
        "bigbasket": bigbasket,
    }


def get(client: TestClient, **params: Any) -> dict[str, Any]:
    response = client.get("/overview", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def aed(item: dict[str, Any]) -> str:
    return str(item["amount"]["aed"])


def test_cards_and_default_range(client: TestClient, sample: dict[str, uuid.UUID]) -> None:
    body = get(client)
    assert body["date_from"] == "2026-01-01"
    assert body["date_to"] == "2026-12-15"
    assert body["display_currency"] == "AED"
    cards = body["cards"]
    assert cards["this_month"] == {"aed": "145.00", "display": "145.00"}  # a + e + h
    assert cards["year_to_date"]["aed"] == "389.00"  # a + b + c + e + h
    assert cards["in_range"]["aed"] == "389.00"
    assert cards["purchase_count"] == 5


def test_trend_has_twelve_zero_filled_months(
    client: TestClient, sample: dict[str, uuid.UUID]
) -> None:
    trend = get(client)["trend"]
    assert [p["month"] for p in trend] == [f"2026-{m:02d}-01" for m in range(1, 13)]
    by_month = {p["month"]: p["amount"]["aed"] for p in trend}
    assert by_month["2026-12-01"] == "145.00"
    assert by_month["2026-11-01"] == "200.00"
    assert by_month["2026-06-01"] == "44.00"
    assert by_month["2026-03-01"] == "0.00"
    # The trend ends with date_to's month, whatever the range start.
    earlier = get(client, date_from="2025-12-01", date_to="2025-12-31")["trend"]
    assert earlier[-1] == {"month": "2025-12-01", "amount": {"aed": "50.00", "display": "50.00"}}
    assert earlier[0]["month"] == "2025-01-01"


def test_categories_split_pro_rata_and_add_up(
    client: TestClient, sample: dict[str, uuid.UUID]
) -> None:
    categories = get(client)["categories"]
    assert categories["parent"] is None
    items = {(i["name"], i["has_children"]): aed(i) for i in categories["items"]}
    assert items == {
        ("Electronics", False): "200.00",
        ("Groceries", True): "129.00",  # 66 + 33 + 30
        (None, False): "60.00",  # 11 + 44 + 5
    }
    assert [i["name"] for i in categories["items"]] == ["Electronics", "Groceries", None]
    assert sum(Decimal(aed(i)) for i in categories["items"]) == Decimal("389.00")


def test_category_drill_down(client: TestClient, sample: dict[str, uuid.UUID]) -> None:
    groceries = sample["groceries"]
    body = get(client, category_id=str(groceries), date_from="2025-01-01")
    assert body["categories"]["parent"] == {"id": str(groceries), "name": "Groceries"}
    items = {i["name"]: (aed(i), i["has_children"], i["id"]) for i in body["categories"]["items"]}
    assert items == {
        "Dairy": ("96.00", False, str(sample["dairy"])),
        "Groceries": ("50.00", False, str(groceries)),  # the line on the parent itself
        "Produce": ("33.00", False, str(sample["produce"])),
    }
    missing = client.get("/overview", params={"category_id": str(uuid.uuid4())})
    assert missing.status_code == 404


def test_merchants_countries_and_recent(client: TestClient, sample: dict[str, uuid.UUID]) -> None:
    body = get(client)
    assert [(m["name"], m["country"], aed(m)) for m in body["merchants"]] == [
        ("Sharaf DG", "AE", "200.00"),
        ("Carrefour", "AE", "140.00"),
        ("BigBasket", "IN", "44.00"),
        (None, None, "5.00"),
    ]
    assert [(c["country"], aed(c)) for c in body["countries"]] == [
        ("AE", "345.00"),
        ("IN", "44.00"),
    ]
    recent = body["recent"]
    assert [r["id"] for r in recent] == [str(sample[k]) for k in ("h", "a", "e", "b", "c")]
    assert recent[0]["date"] == "2026-12-10"
    assert recent[-1] | {"id": None} == {
        "id": None,
        "kind": "invoice",
        "invoice_id": str(sample["c"]),
        "date": "2026-06-01",
        "merchant": "BigBasket",
        "currency": "INR",
        "grand_total": "1000.00",
        "grand_total_aed": "44.00",
        "grand_total_display": "44.00",
    }


def test_a_refund_reduces_the_categories_it_refunds(client: TestClient, asha: User) -> None:
    # S-22.2: a refund is stored negative, lines included. A purchase's discount line still
    # doesn't share its total; a refund's charge kept back (a positive line) doesn't either.
    gadgets, food = add_category("Gadgets"), add_category("Food")
    day = dt.date(2026, 5, 1)
    bought: list[tuple[str, uuid.UUID | None]] = [
        ("200.00", gadgets),
        ("110.00", food),
        ("-10.00", food),  # a discount
    ]
    add_invoice(asha.id, date=day, total="300.00", lines=bought)
    add_invoice(asha.id, date=day, total="-150.00", lines=[("-200.00", gadgets), ("50.00", food)])
    body = get(client)
    items = {i["name"]: aed(i) for i in body["categories"]["items"]}
    assert items == {"Gadgets": "43.55", "Food": "106.45"}  # 193.55 - 150, 106.45
    assert body["cards"]["in_range"]["aed"] == "150.00"


def test_top_ten_merchants(client: TestClient, db: Session, asha: User) -> None:
    for n in range(12):
        shop = add_merchant(db, f"Shop {n:02d}")
        add_invoice(asha.id, date=dt.date(2026, 5, 1), total=f"{n + 1}.00", merchant_id=shop)
    merchants = get(client)["merchants"]
    assert [m["name"] for m in merchants] == [f"Shop {n:02d}" for n in range(11, 1, -1)]


def test_filters(client: TestClient, sample: dict[str, uuid.UUID]) -> None:
    india = get(client, country="in")
    assert india["cards"]["in_range"]["aed"] == "44.00"
    assert india["cards"]["this_month"]["aed"] == "0.00"
    assert [c["country"] for c in india["countries"]] == ["IN"]

    november = get(client, date_from="2026-11-01", date_to="2026-11-30")
    assert november["cards"]["in_range"]["aed"] == "200.00"
    assert november["cards"]["purchase_count"] == 1
    # The fixed-period cards ignore the range.
    assert november["cards"]["year_to_date"]["aed"] == "389.00"
    assert [r["id"] for r in november["recent"]] == [str(sample["b"])]

    bad = client.get("/overview", params={"date_from": "2026-12-01", "date_to": "2026-11-01"})
    assert bad.status_code == 400
    future_start = client.get("/overview", params={"date_from": "2027-02-01"})
    assert future_start.status_code == 400


def test_alerts(client: TestClient, sample: dict[str, uuid.UUID], asha: User) -> None:
    add_near_duplicate(asha.id)
    alerts = get(client, country="AE", date_from="2026-12-14")["alerts"]
    assert alerts == {
        "needs_review": 1,
        "possible_duplicates": 1,
        "not_converted": 1,
        "possible_double_counts": 0,
        "possible_card_payments": 0,
        "untyped": 0,
    }


@pytest.mark.usefixtures("rates")
def test_display_currency(client: TestClient, asha: User) -> None:
    add_invoice(asha.id, date=MONDAY, total="100.00")
    show_in(client, "INR")
    body = get(client, date_from="2024-03-01", date_to="2024-03-31")
    assert body["display_currency"] == "INR"
    expected = str(in_inr("100.00", MONDAY))
    assert body["cards"]["in_range"] == {"aed": "100.00", "display": expected}
    assert body["recent"][0]["grand_total_display"] == expected
    # No INR rate for a day without ECB data: display is None, AED still given.
    add_invoice(asha.id, date=dt.date(2026, 12, 3), total="10.00")
    later = get(client)
    assert later["cards"]["this_month"] == {"aed": "10.00", "display": None}


def test_isolation(db: Session, asha: User, sample: dict[str, uuid.UUID]) -> None:
    make_user(db, email="ben@example.com", name="Ben")
    with signed_in("ben@example.com") as ben:
        body = get(ben, date_from="2020-01-01")
    assert body["cards"]["in_range"]["aed"] == "0.00"
    assert body["cards"]["purchase_count"] == 0
    assert body["merchants"] == body["countries"] == body["recent"] == []
    assert body["categories"]["items"] == []
    assert body["alerts"] == {
        "needs_review": 0,
        "possible_duplicates": 0,
        "not_converted": 0,
        "possible_double_counts": 0,
        "possible_card_payments": 0,
        "untyped": 0,
    }


def test_signed_out() -> None:
    with TestClient(app) as anonymous:
        assert anonymous.get("/overview").status_code == 401


# --- Demo data, checked against plain SQL (the same checks as in the story report) ---

DEMO_PASSWORD = "demo password for tests"  # noqa: S105 - test value

# The user's spend ledger lines (S-29.1): `id` is an invoice line's invoice.
SPEND = """
    SELECT l.kind, CASE WHEN l.kind = 'invoice' THEN l.id END AS id, l.user_id,
           l.aed AS grand_total_aed, l.day, l.country, l.merchant_id, l.merchant, l.category_id
    FROM spend_ledger l JOIN users u ON u.id = l.user_id
    WHERE u.email = :email
"""
TOTAL_SQL = f"""
    SELECT coalesce(sum(grand_total_aed), 0),
           count(*) FILTER (WHERE kind IN ('invoice', 'statement')) FROM ({SPEND}) s
    WHERE day BETWEEN :start AND :end
"""  # noqa: S608 - fixed text
# A statement row's merchant name joins the one invoice merchant of that name, if there is one.
MERCHANTS_SQL = f"""
    WITH s AS (SELECT * FROM ({SPEND}) s WHERE day BETWEEN :start AND :end),
    named AS (
        SELECT lower(m.name) AS name, min(m.id::text) AS id FROM merchants m
        WHERE m.id IN (SELECT merchant_id FROM s) GROUP BY lower(m.name) HAVING count(*) = 1
    ),
    keyed AS (
        SELECT s.*, coalesce(s.merchant_id::text, n.id, 'name:' || s.merchant) AS key
        FROM s LEFT JOIN named n ON n.name = lower(s.merchant)
        WHERE s.kind IN ('invoice', 'statement') OR s.merchant_id IS NOT NULL
    )
    SELECT coalesce(m.name, min(k.merchant)), m.country, sum(k.grand_total_aed) AS aed
    FROM keyed k LEFT JOIN merchants m ON m.id::text = k.key
    GROUP BY k.key, m.name, m.country ORDER BY aed DESC, k.key LIMIT 10
"""  # noqa: S608
COUNTRIES_SQL = f"""
    SELECT country, sum(grand_total_aed) AS aed FROM ({SPEND}) s
    WHERE day BETWEEN :start AND :end GROUP BY country ORDER BY aed DESC
"""  # noqa: S608
CATEGORIES_SQL = f"""
    WITH RECURSIVE tree AS (
        SELECT id, id AS top, name FROM categories WHERE parent_id IS NULL
        UNION ALL
        SELECT c.id, t.top, t.name FROM categories c JOIN tree t ON c.parent_id = t.id
    ),
    lines AS (
        SELECT invoice_id, category_id, line_total,
               sum(line_total) OVER (PARTITION BY invoice_id) AS lines_total
        FROM line_items WHERE line_total > 0
    )
    SELECT CASE WHEN s.kind = 'cash' THEN 'Cash (unaccounted)' ELSE tree.name END,
           round(sum(CASE WHEN l.invoice_id IS NULL THEN s.grand_total_aed
                          ELSE s.grand_total_aed * l.line_total / l.lines_total END), 2)
    FROM ({SPEND}) s
    LEFT JOIN lines l ON l.invoice_id = s.id
    LEFT JOIN tree ON tree.id = coalesce(l.category_id, s.category_id)
    WHERE day BETWEEN :start AND :end
    GROUP BY 1
"""  # noqa: S608


def test_demo_numbers_match_sql(
    db: Session, owner_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with system_session() as system:
        load_migration().seed(system.connection())
        system.commit()
    demo.seed_demo(db, DEMO_PASSWORD, TODAY)

    def sql(query: str, **params: Any) -> list[Any]:
        with owner_engine.connect() as conn:
            return list(conn.execute(text(query), params).all())

    for spec in demo.DEMO_USERS:
        with signed_in(spec.email, DEMO_PASSWORD) as client:
            body = get(client)  # warm up: the first request also fills caches
            # Best of three, so one slow run on a busy machine doesn't fail the budget; a real
            # slowdown makes all three slow.
            timings = []
            for _ in range(3):
                started = time.perf_counter()
                get(client)
                timings.append(time.perf_counter() - started)
        elapsed = min(timings)
        assert elapsed < 1.0, f"overview took {elapsed:.2f}s"

        window = {"email": spec.email, "start": dt.date(2026, 1, 1), "end": TODAY}
        total, count = sql(TOTAL_SQL, **window)[0]
        assert Decimal(body["cards"]["in_range"]["aed"]) == total
        assert body["cards"]["purchase_count"] == count > 100
        month, _ = sql(TOTAL_SQL, **window | {"start": dt.date(2026, 12, 1)})[0]
        assert Decimal(body["cards"]["this_month"]["aed"]) == month

        merchants = sql(MERCHANTS_SQL, **window)
        assert [(m["name"], m["country"], Decimal(aed(m))) for m in body["merchants"]] == [
            tuple(row) for row in merchants
        ]
        countries = sql(COUNTRIES_SQL, **window)
        assert [(c["country"], Decimal(aed(c))) for c in body["countries"]] == countries

        categories = dict(sql(CATEGORIES_SQL, **window))
        assert {i["name"]: Decimal(aed(i)) for i in body["categories"]["items"]} == categories
        assert abs(sum(categories.values()) - total) <= Decimal("0.05")

        for point in body["trend"]:
            first = dt.date.fromisoformat(point["month"])
            last = service.add_months(first, 1) - dt.timedelta(days=1)
            expected, _ = sql(TOTAL_SQL, **window | {"start": first, "end": last})[0]
            assert Decimal(point["amount"]["aed"]) == expected

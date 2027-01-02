"""Insights: dining, merchants and platforms (S-23.1).

Invoices are inserted directly as rows; no pipeline or AI service is involved. The demo test seeds
the demo data and checks every number against plain SQL run as app_owner (acceptance).
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from app import demo
from app.admin.spending import as_app_admin
from app.db import user_session
from app.insights.dining import is_dining
from app.main import app
from app.models import Document, DocumentStatus, Invoice, LineItem, Merchant, User
from app.overview import service as overview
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
DEMO_PASSWORD = "demo password for tests"  # noqa: S105 - test value
INR_RATE = Decimal("0.044")
DINING = "dining"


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


def merchant(name: str, country: str = "AE", platform: str | None = None) -> uuid.UUID:
    with system_session() as db:
        found = db.scalar(
            select(Merchant.id).where(
                Merchant.normalised_name == name.lower(), Merchant.country == country
            )
        )
        if found is None:
            row = Merchant(
                name=name, normalised_name=name.lower(), country=country, platform=platform
            )
            db.add(row)
            db.commit()
            found = row.id
    return found


def bill(
    user_id: uuid.UUID,
    on: dt.date,
    total: str,
    *,
    shop: str | None = "Al Mallah",
    country: str = "AE",
    platform: str | None = None,
    currency: str = "AED",
    category: str | None = "restaurant",
    fields: dict[str, Any] | None = None,
    natures: tuple[tuple[str, str | None], ...] = (),
    counts: bool = True,
) -> uuid.UUID:
    """One invoice, with the given lines (line total, purchase nature); INR at `INR_RATE`."""
    amount = Decimal(total)
    rate = INR_RATE if currency == "INR" else Decimal(1)
    extras: dict[str, Any] = {"category": category} if category else {}
    if fields:
        extras["category_fields"] = fields
    merchant_id = merchant(shop, country, platform) if shop else None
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
            country=country,
            currency=currency,
            grand_total=amount,
            fx_rate=rate,
            grand_total_aed=(amount * rate).quantize(Decimal("0.01")),
            extras=extras,
            counts_in_totals=counts,
        )
        db.add(invoice)
        db.flush()
        for line_no, (line_total, nature) in enumerate(natures, start=1):
            db.add(
                LineItem(
                    user_id=user_id,
                    invoice_id=invoice.id,
                    line_no=line_no,
                    description_raw=f"item {line_no}",
                    line_total=Decimal(line_total),
                    purchase_nature=nature,
                )
            )
        db.commit()
        return invoice.id


def get(client: TestClient, path: str, **params: Any) -> dict[str, Any]:
    response = client.get(f"/insights/{path}", params=params)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def aed(amount: dict[str, Any] | None) -> Decimal | None:
    return None if amount is None else Decimal(amount["aed"])


# --- What counts as dining ---------------------------------------------------------------------


@dataclass
class L:
    line_total: Decimal | None
    purchase_nature: str | None


def test_a_restaurants_bill_is_dining_whatever_its_lines() -> None:
    assert is_dining("restaurant", [])
    assert is_dining("restaurant", [L(Decimal(10), "consumable")])


def test_other_bills_are_dining_when_most_of_their_lines_are() -> None:
    assert is_dining("grocery", [L(Decimal(30), DINING), L(Decimal(10), "consumable")])
    # A coffee in a grocery basket doesn't make it a meal out.
    assert not is_dining("grocery", [L(Decimal(5), DINING), L(Decimal(95), "consumable")])
    assert not is_dining(None, [])
    # No totals printed: count the lines.
    assert is_dining(None, [L(None, DINING), L(None, DINING), L(None, "consumable")])
    assert not is_dining(None, [L(None, DINING), L(None, "consumable")])


# --- Dining ------------------------------------------------------------------------------------


def test_dining_spend_visits_average_tips_and_service_charges(
    client: TestClient, asha: User
) -> None:
    bill(asha.id, dt.date(2026, 12, 2), "120.00", fields={"tip": "10.00"})
    bill(
        asha.id,
        dt.date(2026, 12, 9),
        "1050.00",
        shop="Saravana Bhavan",
        country="IN",
        currency="INR",
        fields={"service_charge": "50.00", "tip": "100.00"},
    )
    bill(asha.id, dt.date(2026, 11, 20), "80.00", fields={"tip": "not a number"})
    # Not a restaurant, but its lines are mostly dining: a meal, without tips read.
    bill(
        asha.id,
        dt.date(2026, 11, 21),
        "60.00",
        shop="Food court",
        category="retail",
        fields={"tip": "5.00"},
        natures=(("50.00", DINING), ("10.00", "consumable")),
    )
    # A refund lowers spend but isn't a visit.
    bill(asha.id, dt.date(2026, 12, 10), "-20.00")
    # Not dining, outside the range, or not counted: left out.
    bill(asha.id, dt.date(2026, 12, 3), "300.00", shop="Lulu", category="grocery")
    bill(asha.id, dt.date(2025, 11, 30), "99.00")
    bill(asha.id, dt.date(2026, 12, 4), "75.00", counts=False)

    body = get(client, "dining")
    assert body["date_from"] == "2026-01-01" and body["date_to"] == "2026-12-15"
    # 120 + 46.20 (1050 INR) + 80 + 60 - 20
    assert aed(body["spend"]) == Decimal("286.20")
    assert body["visits"] == 4
    assert aed(body["average"]) == Decimal("71.55")
    assert aed(body["tips"]) == Decimal("14.40")  # 10 + 100 INR
    assert aed(body["service_charges"]) == Decimal("2.20")  # 50 INR
    months = {m["month"]: m for m in body["months"]}
    assert len(body["months"]) == 12
    assert aed(months["2026-12-01"]["spend"]) == Decimal("146.20")
    assert months["2026-12-01"]["visits"] == 2
    assert aed(months["2026-11-01"]["average"]) == Decimal("70.00")
    assert months["2026-10-01"]["visits"] == 0 and months["2026-10-01"]["average"] is None


def test_dining_in_a_chosen_range(client: TestClient, asha: User) -> None:
    bill(asha.id, dt.date(2026, 3, 5), "40.00")
    bill(asha.id, dt.date(2026, 4, 5), "60.00")
    body = get(client, "dining", date_from="2026-03-01", date_to="2026-03-31")
    assert aed(body["spend"]) == Decimal("40.00")
    assert [m["month"] for m in body["months"]] == ["2026-03-01"]


def test_no_dining_shows_zeros(client: TestClient) -> None:
    body = get(client, "dining")
    assert aed(body["spend"]) == 0 and body["visits"] == 0 and body["average"] is None
    assert aed(body["tips"]) == 0


def test_a_backwards_range_is_refused(client: TestClient) -> None:
    for path in ("dining", "merchants"):
        response = client.get(
            f"/insights/{path}", params={"date_from": "2026-05-01", "date_to": "2026-04-01"}
        )
        assert response.status_code == 400


# --- Merchants and platforms -------------------------------------------------------------------


def test_top_merchants_with_visits_average_and_last_visit(client: TestClient, asha: User) -> None:
    bill(asha.id, dt.date(2026, 10, 1), "100.00", shop="Lulu", category="grocery")
    bill(asha.id, dt.date(2026, 11, 1), "200.00", shop="Lulu", category="grocery")
    bill(asha.id, dt.date(2026, 11, 2), "-30.00", shop="Lulu", category="grocery")
    bill(asha.id, dt.date(2026, 12, 1), "50.00", shop="Al Mallah")
    bill(asha.id, dt.date(2026, 12, 1), "999.00", shop=None)  # unknown merchant: left out

    body = get(client, "merchants")
    rows = [
        (m["name"], aed(m["spend"]), m["visits"], aed(m["average"]), m["last_visit"])
        for m in body["merchants"]
    ]
    assert rows == [
        ("Lulu", Decimal("270.00"), 2, Decimal("135.00"), "2026-11-01"),
        ("Al Mallah", Decimal("50.00"), 1, Decimal("50.00"), "2026-12-01"),
    ]


def test_a_platform_is_compared_across_countries(client: TestClient, asha: User) -> None:
    bill(
        asha.id,
        dt.date(2026, 9, 1),
        "300.00",
        shop="Amazon.ae",
        platform="Amazon",
        category="ecommerce",
    )
    bill(
        asha.id,
        dt.date(2026, 9, 2),
        "100.00",
        shop="Amazon.ae",
        platform="Amazon",
        category="ecommerce",
    )
    bill(
        asha.id,
        dt.date(2026, 9, 3),
        "2500.00",
        shop="Amazon.in",
        country="IN",
        currency="INR",
        platform="amazon ",
        category="ecommerce",
    )
    bill(
        asha.id,
        dt.date(2026, 9, 4),
        "45.00",
        shop="Netflix",
        platform="Netflix",
        category="subscription",
    )

    platforms = get(client, "merchants")["platforms"]
    assert [p["name"] for p in platforms] == ["Amazon", "Netflix"]  # several countries first
    amazon = platforms[0]
    assert aed(amazon["spend"]) == Decimal("510.00") and amazon["visits"] == 3
    countries = [
        (c["country"], aed(c["spend"]), c["visits"], aed(c["average"]), c["currency"])
        for c in amazon["countries"]
    ]
    assert countries == [
        ("AE", Decimal("400.00"), 2, Decimal("200.00"), "AED"),
        ("IN", Decimal("110.00"), 1, Decimal("110.00"), "INR"),
    ]
    assert Decimal(amazon["countries"][1]["original"]) == Decimal("2500.00")


def test_mixed_currencies_in_one_country_give_no_original_amount(
    client: TestClient, asha: User
) -> None:
    bill(asha.id, dt.date(2026, 9, 1), "30.00", shop="Uber", platform="Uber", category=None)
    bill(
        asha.id,
        dt.date(2026, 9, 2),
        "500.00",
        shop="Uber",
        platform="Uber",
        currency="INR",
        category=None,
    )
    (country,) = get(client, "merchants")["platforms"][0]["countries"]
    assert country["currency"] is None and country["original"] is None
    assert aed(country["spend"]) == Decimal("52.00")


# --- Isolation and "view as" -------------------------------------------------------------------


def test_another_users_spend_never_shows(client: TestClient, db: Session) -> None:
    bob = make_user(db, email="bob@example.com", name="Bob")
    bill(bob.id, dt.date(2026, 12, 1), "50.00", fields={"tip": "5.00"}, platform="Talabat")
    assert get(client, "dining")["visits"] == 0
    merchants = get(client, "merchants")
    assert merchants["merchants"] == [] and merchants["platforms"] == []


def test_signed_out() -> None:
    with TestClient(app) as anonymous:
        for path in ("dining", "merchants"):
            assert anonymous.get(f"/insights/{path}").status_code == 401


def test_the_admin_view_shows_tips_and_service_charges_of_restaurant_bills_only(
    asha: User, db: Session
) -> None:
    printed = {"tip": "5.00", "service_charge": "7.00"}
    bill(asha.id, dt.date(2026, 12, 1), "50.00", fields=printed)
    bill(
        asha.id,
        dt.date(2026, 12, 1),
        "90.00",
        shop="DEWA",
        category="utility",
        fields=printed | {"account_last4": "1234"},
    )
    merchant("Amazon.ae", platform="Amazon")
    with as_app_admin(db):
        rows = db.execute(
            text(
                "SELECT category, restaurant_tip, restaurant_service_charge "
                "FROM admin_spending_invoices ORDER BY category"
            )
        ).all()
        platforms = db.execute(
            text("SELECT platform FROM admin_spending_merchants WHERE name = 'Amazon.ae'")
        ).scalars()
        assert list(platforms) == ["Amazon"]
    assert [tuple(r) for r in rows] == [("restaurant", "5.00", "7.00"), ("utility", None, None)]


@pytest.fixture
def viewing(admin_client: TestClient, asha: User) -> TestClient:  # noqa: F811
    response = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert response.status_code == 200, response.text
    return admin_client


def test_view_as_shows_the_same_insights_from_the_views(
    asha: User,
    inr_display: None,  # noqa: F811
    client: TestClient,
    viewing: TestClient,
    statements: list[str],  # noqa: F811
) -> None:
    bill(asha.id, dt.date(2026, 12, 2), "120.00", fields={"tip": "10.00", "service_charge": "6.00"})
    bill(
        asha.id,
        dt.date(2026, 11, 21),
        "60.00",
        shop="Food court",
        category="retail",
        natures=(("60.00", DINING),),
    )
    bill(
        asha.id,
        dt.date(2026, 9, 1),
        "300.00",
        shop="Amazon.ae",
        platform="Amazon",
        category="ecommerce",
    )
    bill(
        asha.id,
        dt.date(2026, 9, 3),
        "2500.00",
        shop="Amazon.in",
        country="IN",
        currency="INR",
        platform="Amazon",
        category="ecommerce",
    )

    for path in ("dining", "merchants"):
        own = get(client, path)
        statements.clear()
        seen = get(viewing, path)
        assert seen == own, path
        read = {name for s in statements for name in _RELATION.findall(s)}
        outside = read - _CTES - {"users"}
        assert outside and all(name.startswith("admin_spending_") for name in outside), outside
    dining = get(client, "dining")
    assert aed(dining["tips"]) == Decimal("10.00") and dining["visits"] == 2
    assert dining["spend"]["display"] is not None


# --- Demo data (acceptance) --------------------------------------------------------------------

# Purchases in the spend ledger (S-29.1): an invoice (`id`) with its FX and bank fees added, or a
# statement row.
SPEND = """
    SELECT l.kind, CASE WHEN l.kind = 'invoice' THEN l.id END AS id, l.day, l.country,
           l.currency, l.amount, l.merchant_id, l.merchant, l.category_id,
           l.aed + coalesce((SELECT sum(f.aed) FROM spend_ledger f
                             WHERE f.kind = 'fx_fee' AND f.invoice_id = l.id), 0)
               AS grand_total_aed,
           i.extras, i.fx_rate, i.extras ->> 'category' AS category
    FROM spend_ledger l JOIN users u ON u.id = l.user_id
    LEFT JOIN invoices i ON i.id = l.id AND l.kind = 'invoice'
    WHERE u.email = :email AND l.kind IN ('invoice', 'statement')
      AND l.day BETWEEN :start AND :end
"""
DINING_SQL = f"""
    WITH lines AS (
        SELECT invoice_id,
               sum(abs(coalesce(line_total, 0))) AS weight,
               sum(abs(coalesce(line_total, 0))) FILTER (WHERE purchase_nature = 'dining')
                   AS dining_weight,
               count(*) AS n,
               count(*) FILTER (WHERE purchase_nature = 'dining') AS dining_n
        FROM line_items GROUP BY invoice_id
    ),
    dining AS (
        SELECT s.* FROM ({SPEND}) s LEFT JOIN lines l ON l.invoice_id = s.id
        WHERE s.category = 'restaurant'
           OR (s.id IS NULL AND s.category_id IN (
                   SELECT id FROM categories WHERE default_purchase_nature = 'dining'))
           OR (l.weight > 0 AND 2 * coalesce(l.dining_weight, 0) > l.weight)
           OR (l.weight = 0 AND 2 * l.dining_n > l.n)
    )
    SELECT date_trunc('month', day)::date AS month,
           sum(grand_total_aed) AS spend,
           count(*) FILTER (WHERE grand_total_aed > 0) AS visits,
           round(coalesce(sum((extras -> 'category_fields' ->> 'tip')::numeric * fx_rate)
                 FILTER (WHERE category = 'restaurant'), 0), 2) AS tips,
           round(coalesce(sum((extras -> 'category_fields' ->> 'service_charge')::numeric
                              * fx_rate) FILTER (WHERE category = 'restaurant'), 0), 2)
               AS service
    FROM dining GROUP BY GROUPING SETS ((month), ()) ORDER BY month NULLS LAST
"""  # noqa: S608 - fixed text
# A statement row's merchant name joins the one invoice merchant of that name, if there is one.
MERCHANTS_SQL = f"""
    WITH s AS ({SPEND}),
    named AS (
        SELECT lower(m.name) AS name, min(m.id::text) AS id FROM merchants m
        WHERE m.id IN (SELECT merchant_id FROM s) GROUP BY lower(m.name) HAVING count(*) = 1
    ),
    keyed AS (
        SELECT s.*, coalesce(s.merchant_id::text, n.id, 'name:' || s.merchant) AS key
        FROM s LEFT JOIN named n ON n.name = lower(s.merchant)
        WHERE s.merchant_id IS NOT NULL OR s.merchant IS NOT NULL
    )
    SELECT coalesce(m.name, min(k.merchant)) AS name, sum(k.grand_total_aed) AS spend,
           count(*) FILTER (WHERE k.grand_total_aed > 0) AS visits,
           max(k.day) FILTER (WHERE k.grand_total_aed > 0) AS last_visit
    FROM keyed k LEFT JOIN merchants m ON m.id::text = k.key
    GROUP BY k.key, m.name ORDER BY spend DESC, k.key LIMIT 10
"""  # noqa: S608
PLATFORMS_SQL = f"""
    SELECT lower(trim(m.platform)) AS platform, s.country, sum(s.grand_total_aed) AS spend,
           count(*) FILTER (WHERE s.grand_total_aed > 0) AS visits
    FROM ({SPEND}) s JOIN merchants m ON m.id = s.merchant_id
    WHERE trim(m.platform) <> '' AND s.id IS NOT NULL
    GROUP BY 1, 2
"""  # noqa: S608


def test_demo_numbers_match_sql(
    db: Session,
    categories: None,
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(overview, "today", lambda *_: DEMO_TODAY)
    demo.seed_demo(db, DEMO_PASSWORD, DEMO_TODAY)

    def sql(query: str, **params: Any) -> list[Any]:
        with owner_engine.connect() as conn:
            return list(conn.execute(text(query), params).all())

    window = {"start": dt.date(2026, 1, 1), "end": DEMO_TODAY}
    for spec in demo.DEMO_USERS:
        params = window | {"email": spec.email}
        with signed_in(spec.email, DEMO_PASSWORD) as client:
            dining = get(client, "dining")
            merchants = get(client, "merchants")

        *months, total = sql(DINING_SQL, **params)
        assert total.visits > 50
        assert (aed(dining["spend"]), dining["visits"]) == (total.spend, total.visits)
        assert aed(dining["average"]) == round(total.spend / total.visits, 2)
        assert aed(dining["tips"]) == total.tips > 0
        assert aed(dining["service_charges"]) == total.service > 0
        by_month = {m.month: m for m in months}
        for point in dining["months"]:
            expected = by_month.get(dt.date.fromisoformat(point["month"]))
            spend = expected.spend if expected else 0
            assert (aed(point["spend"]), point["visits"]) == (
                spend,
                expected.visits if expected else 0,
            )

        assert [
            (m["name"], aed(m["spend"]), m["visits"], m["last_visit"])
            for m in merchants["merchants"]
        ] == [
            (r.name, r.spend, r.visits, r.last_visit.isoformat())
            for r in sql(MERCHANTS_SQL, **params)
        ]

        found = {
            (p["name"].casefold(), c["country"]): (aed(c["spend"]), c["visits"])
            for p in merchants["platforms"]
            for c in p["countries"]
        }
        assert found == {
            (r.platform, r.country): (r.spend, r.visits) for r in sql(PLATFORMS_SQL, **params)
        }

    # The UAE user's Amazon orders in both countries sit side by side.
    with signed_in(demo.DEMO_USERS[0].email, DEMO_PASSWORD) as client:
        amazon = next(p for p in get(client, "merchants")["platforms"] if p["name"] == "Amazon")
    assert {c["country"] for c in amazon["countries"]} == {"AE", "IN"}

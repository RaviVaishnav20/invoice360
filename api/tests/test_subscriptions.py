"""Subscriptions on the Recurring tab (S-21.3): detection, period, next renewal, the monthly
equivalent, ended ones, isolation and "view as". Rows are inserted directly; no pipeline or AI
service is involved. The last test seeds the demo data (acceptance: Netflix and iCloud+).
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app import demo
from app.admin.spending import as_app_admin
from app.db import user_session
from app.main import app
from app.models import Category, Document, DocumentStatus, Invoice, LineItem, Merchant, User
from app.overview import service as overview
from app.recurring.subscriptions import Period, shift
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


def merchant(name: str) -> uuid.UUID:
    with system_session() as db:
        found = db.scalar(select(Merchant.id).where(Merchant.normalised_name == name.lower()))
        if found is None:
            row = Merchant(name=name, normalised_name=name.lower(), country="AE")
            db.add(row)
            db.commit()
            found = row.id
    return found


def category_id(name: str) -> uuid.UUID:
    with system_session() as db:
        found = db.scalar(select(Category.id).where(Category.name == name))
    assert found is not None, name
    return found


def charge(
    user_id: uuid.UUID,
    on: dt.date,
    shop: str,
    total: str,
    *,
    currency: str = "AED",
    aed: str | None = None,
    category: str | None = None,
    doc_kind: str | None = "tax_invoice",
    fields: dict[str, Any] | None = None,
    line_category: uuid.UUID | None = None,
    status: DocumentStatus = DocumentStatus.PROCESSED,
) -> uuid.UUID:
    """One invoice from `shop`, with one line for the whole amount."""
    amount = Decimal(total)
    extras: dict[str, Any] = {"category": category} if category else {}
    if fields:
        extras["category_fields"] = fields
    merchant_id = merchant(shop)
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
            merchant_id=merchant_id,
            doc_kind=doc_kind,
            date=on,
            country="AE",
            currency=currency,
            grand_total=amount,
            grand_total_aed=Decimal(aed) if aed else amount,
            fx_rate=Decimal(aed) / amount if aed else Decimal(1),
            extras=extras,
        )
        db.add(invoice)
        db.flush()
        db.add(
            LineItem(
                user_id=user_id,
                invoice_id=invoice.id,
                line_no=1,
                description_raw=f"{shop} charge",
                line_total=amount,
                category_id=line_category,
            )
        )
        db.commit()
        return invoice.id


def monthly_from(start: dt.date, count: int) -> list[dt.date]:
    return [shift(start, Period.MONTHLY, n) for n in range(count)]


def subs(client: TestClient) -> dict[str, Any]:
    response = client.get("/recurring")
    assert response.status_code == 200, response.text
    return dict(response.json()["subscriptions"])


def names(body: dict[str, Any]) -> list[str]:
    return [s["name"] for s in body["items"]]


def by_name(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["name"]: s for s in body["items"]}


SUB = "subscription"


# --- Period and renewal arithmetic --------------------------------------------------------------


def test_shift_keeps_month_ends_in_range() -> None:
    assert shift(dt.date(2026, 1, 31), Period.MONTHLY) == dt.date(2026, 2, 28)
    assert shift(dt.date(2024, 2, 29), Period.YEARLY) == dt.date(2025, 2, 28)
    assert shift(dt.date(2026, 11, 30), Period.QUARTERLY) == dt.date(2027, 2, 28)
    assert shift(dt.date(2026, 12, 28), Period.WEEKLY) == dt.date(2027, 1, 4)


# --- Detection --------------------------------------------------------------------------------


def test_a_subscription_bill_shows_with_its_printed_renewal(client: TestClient, asha: User) -> None:
    invoice_id = charge(
        asha.id,
        dt.date(2026, 12, 9),
        "Apple",
        "10.99",
        category=SUB,
        fields={
            "service": "iCloud+",
            "plan": "200 GB",
            "period": "monthly",
            "renewal_date": "2027-01-09",
        },
    )
    body = subs(client)
    [item] = body["items"]
    assert item["name"] == "iCloud+"
    assert item["merchant"] == "Apple"
    assert item["plan"] == "200 GB"
    assert item["period"] == "monthly"
    assert item["period_source"] == "invoice"
    assert item["next_renewal_on"] == "2027-01-09"
    assert item["renewal_source"] == "invoice"
    assert item["active"] is True
    assert item["amount"]["aed"] == "10.99"
    assert item["monthly"]["aed"] == "10.99"
    assert item["last_invoice_id"] == str(invoice_id)
    assert item["charges"] == 1
    assert body["monthly_total"]["aed"] == "10.99"
    assert body["counted"] == 1


def test_the_subscription_document_kind_is_enough(client: TestClient, asha: User) -> None:
    charge(asha.id, dt.date(2026, 12, 1), "Gym", "250.00", doc_kind="subscription")
    [item] = subs(client)["items"]
    assert item["name"] == "Gym"
    assert item["period"] is None  # one charge, nothing printed
    assert item["next_renewal_on"] is None
    assert item["monthly"] is None
    assert item["active"] is True


def test_lines_in_the_subscriptions_category_are_enough(
    client: TestClient, asha: User, categories: None
) -> None:
    subscriptions = category_id("Subscriptions")
    for day in monthly_from(dt.date(2026, 10, 15), 3):
        charge(asha.id, day, "Dropbox", "44.03", line_category=subscriptions)
    [item] = subs(client)["items"]
    assert item["name"] == "Dropbox"
    assert item["period"] == "monthly"
    assert item["period_source"] == "pattern"
    assert item["next_renewal_on"] == "2027-01-15"
    assert item["renewal_source"] == "estimated"
    assert item["charges"] == 3


def test_a_merchant_charging_the_same_each_month_is_found(client: TestClient, asha: User) -> None:
    for day, total in zip(
        monthly_from(dt.date(2026, 9, 20), 3), ("55.00", "55.00", "60.00"), strict=True
    ):
        charge(asha.id, day, "Fitness First", total, category="services")
    [item] = subs(client)["items"]
    assert item["name"] == "Fitness First"
    assert item["period"] == "monthly"
    assert item["amount"]["aed"] == "60.00"
    assert item["next_renewal_on"] == "2026-12-20"


def test_a_merchant_charging_the_same_each_year_is_found(client: TestClient, asha: User) -> None:
    charge(asha.id, dt.date(2025, 3, 2), "Norton", "199.00")
    charge(asha.id, dt.date(2026, 3, 2), "Norton", "209.00")
    [item] = subs(client)["items"]
    assert item["period"] == "yearly"
    assert item["next_renewal_on"] == "2027-03-02"
    assert item["monthly"]["aed"] == "17.42"  # 209 / 12


def test_patterns_that_are_not_subscriptions_are_left_out(
    client: TestClient, asha: User, categories: None
) -> None:
    months = monthly_from(dt.date(2026, 9, 10), 4)
    # Utilities: monthly and steady, but bills, not subscriptions.
    for day in months:
        charge(asha.id, day, "DEWA", "380.00", category="utility")
    utilities = category_id("Utilities and telecom")
    for day in months:
        charge(asha.id, day, "du", "150.00", line_category=utilities)
    # Monthly, but the amounts vary too much.
    for day, total in zip(months, ("120.00", "300.00", "90.00", "210.00"), strict=True):
        charge(asha.id, day, "Carrefour", total, category="grocery")
    # Steady, but not monthly.
    for n in range(4):
        charge(asha.id, dt.date(2026, 10, 1) + dt.timedelta(days=12 * n), "Salon", "80.00")
    # Only two monthly charges.
    for day in months[-2:]:
        charge(asha.id, day, "Spotify", "21.99")
    assert subs(client)["items"] == []


def test_only_counted_documents_are_charges(client: TestClient, asha: User) -> None:
    charge(asha.id, dt.date(2026, 12, 1), "Netflix", "39.00", category=SUB)
    charge(
        asha.id,
        dt.date(2026, 12, 2),
        "Anghami",
        "19.99",
        category=SUB,
        status=DocumentStatus.FAILED,
    )
    assert names(subs(client)) == ["Netflix"]


# --- Grouping ---------------------------------------------------------------------------------


def test_one_merchant_with_two_services_shows_twice(client: TestClient, asha: User) -> None:
    charge(
        asha.id, dt.date(2026, 12, 9), "Apple", "10.99", category=SUB, fields={"service": "iCloud+"}
    )
    charge(
        asha.id,
        dt.date(2026, 12, 4),
        "Apple",
        "21.99",
        category=SUB,
        fields={"service": "Apple Music"},
    )
    charge(
        asha.id,
        dt.date(2026, 11, 4),
        "Apple",
        "21.99",
        category=SUB,
        fields={"service": "apple music"},
    )
    body = by_name(subs(client))
    assert set(body) == {"iCloud+", "Apple Music"}
    assert body["Apple Music"]["charges"] == 2
    assert body["iCloud+"]["charges"] == 1


def test_charges_without_a_service_join_the_merchants_only_one(
    client: TestClient, asha: User
) -> None:
    charge(asha.id, dt.date(2026, 10, 3), "Netflix", "39.00", category=SUB)
    charge(asha.id, dt.date(2026, 11, 3), "Netflix", "39.00", category=SUB)
    charge(
        asha.id,
        dt.date(2026, 12, 3),
        "Netflix",
        "45.00",
        category=SUB,
        fields={"service": "Netflix"},
    )
    [item] = subs(client)["items"]
    assert item["charges"] == 3
    assert item["first_charged_on"] == "2026-10-03"
    assert item["period"] == "monthly"  # from the gaps, nothing printed
    assert item["amount"]["aed"] == "45.00"  # the latest charge


# --- Period, renewal and the total ------------------------------------------------------------


def test_the_printed_period_wins_and_sets_the_monthly_equivalent(
    client: TestClient, asha: User
) -> None:
    charge(
        asha.id,
        dt.date(2026, 6, 4),
        "Microsoft",
        "359.00",
        category=SUB,
        fields={"period": "yearly"},
    )
    charge(
        asha.id,
        dt.date(2026, 11, 20),
        "Times",
        "30.00",
        category=SUB,
        fields={"period": "quarterly"},
    )
    charge(
        asha.id, dt.date(2026, 12, 10), "Paper", "12.00", category=SUB, fields={"period": "weekly"}
    )
    body = by_name(subs(client))
    assert body["Microsoft"]["next_renewal_on"] == "2027-06-04"
    assert body["Microsoft"]["monthly"]["aed"] == "29.92"
    assert body["Times"]["next_renewal_on"] == "2027-02-20"
    assert body["Times"]["monthly"]["aed"] == "10.00"
    assert body["Paper"]["next_renewal_on"] == "2026-12-17"
    assert body["Paper"]["monthly"]["aed"] == "52.00"
    assert subs(client)["monthly_total"]["aed"] == "91.92"


def test_a_renewal_date_before_the_charge_is_ignored(client: TestClient, asha: User) -> None:
    charge(
        asha.id,
        dt.date(2026, 12, 9),
        "Apple",
        "10.99",
        category=SUB,
        fields={"period": "monthly", "renewal_date": "2026-12-01"},
    )
    [item] = subs(client)["items"]
    assert item["next_renewal_on"] == "2027-01-09"
    assert item["renewal_source"] == "estimated"


def test_bad_printed_values_are_ignored(client: TestClient, asha: User) -> None:
    charge(
        asha.id,
        dt.date(2026, 12, 9),
        "Apple",
        "10.99",
        category=SUB,
        fields={"period": "fortnightly", "renewal_date": "next month", "service": "  "},
    )
    [item] = subs(client)["items"]
    assert item["name"] == "Apple"
    assert item["period"] is None
    assert item["next_renewal_on"] is None


def test_category_fields_of_other_categories_are_not_read(client: TestClient, asha: User) -> None:
    charge(
        asha.id,
        dt.date(2026, 12, 9),
        "Shahid",
        "25.00",
        doc_kind="subscription",
        category="services",
        fields={"service": "Haircut", "period": "monthly"},
    )
    [item] = subs(client)["items"]
    assert item["name"] == "Shahid"
    assert item["period"] is None


def test_an_ended_subscription_is_listed_last_and_not_counted(
    client: TestClient, asha: User
) -> None:
    # Last charged in August, due in September: more than 10 days late.
    for day in monthly_from(dt.date(2026, 6, 1), 3):
        charge(asha.id, day, "Disney+", "35.00", category=SUB, fields={"period": "monthly"})
    # Due on 10 December: inside the grace days, still running.
    charge(
        asha.id,
        dt.date(2026, 11, 10),
        "Netflix",
        "39.00",
        category=SUB,
        fields={"period": "monthly"},
    )
    # Last charged over a year ago: no longer listed.
    charge(
        asha.id, dt.date(2025, 10, 1), "Hulu", "30.00", category=SUB, fields={"period": "monthly"}
    )
    body = subs(client)
    assert names(body) == ["Netflix", "Disney+"]
    netflix, disney = body["items"]
    assert netflix["active"] is True
    assert netflix["next_renewal_on"] == "2026-12-10"
    assert disney["active"] is False
    assert disney["monthly"] is None
    assert disney["last_charged_on"] == "2026-08-01"
    assert body["monthly_total"]["aed"] == "39.00"
    assert body["counted"] == 1


def test_running_ones_are_ordered_by_next_renewal(client: TestClient, asha: User) -> None:
    charge(asha.id, dt.date(2026, 12, 9), "B", "10.00", category=SUB, fields={"period": "monthly"})
    charge(asha.id, dt.date(2026, 12, 2), "C", "10.00", category=SUB)
    charge(asha.id, dt.date(2026, 12, 3), "A", "10.00", category=SUB, fields={"period": "monthly"})
    assert names(subs(client)) == ["A", "B", "C"]


def test_amounts_show_aed_and_the_original_currency(client: TestClient, asha: User) -> None:
    charge(
        asha.id,
        dt.date(2026, 12, 15),
        "Dropbox",
        "11.99",
        currency="USD",
        aed="44.03",
        category=SUB,
        fields={"period": "monthly"},
    )
    [item] = subs(client)["items"]
    assert item["amount"]["aed"] == "44.03"
    assert item["original_amount"] == "11.99"
    assert item["original_currency"] == "USD"


def test_no_subscriptions(client: TestClient) -> None:
    body = subs(client)
    assert body == {"items": [], "monthly_total": {"aed": "0.00", "display": "0.00"}, "counted": 0}


# --- Isolation and "view as" ------------------------------------------------------------------


def test_another_users_subscriptions_never_show(
    client: TestClient, asha: User, db: Session
) -> None:
    bob = make_user(db, email="bob@example.com", name="Bob")
    charge(bob.id, dt.date(2026, 12, 9), "Netflix", "39.00", category=SUB)
    assert subs(client)["items"] == []


def test_signed_out() -> None:
    with TestClient(app) as anonymous:
        assert anonymous.get("/recurring").status_code == 401


def test_the_admin_view_shows_subscription_fields_of_subscription_bills_only(
    asha: User, db: Session
) -> None:
    fields = {"service": "iCloud+", "period": "monthly", "account_last4": "1234"}
    charge(asha.id, dt.date(2026, 12, 9), "Apple", "10.99", category=SUB, fields=fields)
    utility = {"service": "electricity", "period_start": "2026-11-01", "account_last4": "9876"}
    charge(asha.id, dt.date(2026, 12, 1), "DEWA", "380.00", category="utility", fields=utility)
    with as_app_admin(db):
        rows = db.execute(
            text(
                "SELECT category, subscription_service, subscription_plan, subscription_period, "
                "subscription_renewal_date FROM admin_spending_invoices ORDER BY category"
            )
        ).all()
    assert [tuple(r) for r in rows] == [
        ("subscription", "iCloud+", None, "monthly", None),
        ("utility", None, None, None, None),
    ]


@pytest.fixture
def viewing(admin_client: TestClient, asha: User) -> TestClient:  # noqa: F811
    response = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert response.status_code == 200, response.text
    return admin_client


def test_view_as_shows_the_same_subscriptions_from_the_views(
    asha: User,
    categories: None,
    inr_display: None,  # noqa: F811
    client: TestClient,
    viewing: TestClient,
    statements: list[str],  # noqa: F811
) -> None:
    charge(
        asha.id,
        dt.date(2026, 12, 9),
        "Apple",
        "10.99",
        category=SUB,
        fields={
            "service": "iCloud+",
            "plan": "200 GB",
            "period": "monthly",
            "renewal_date": "2027-01-09",
        },
    )
    for day in monthly_from(dt.date(2026, 10, 15), 3):
        charge(asha.id, day, "Dropbox", "44.03", line_category=category_id("Subscriptions"))
    # A utility bill's fields (an account number) are never read.
    charge(asha.id, dt.date(2026, 12, 1), "DEWA", "380.00", category="utility")

    own = subs(client)
    statements.clear()
    seen = subs(viewing)
    assert seen == own
    assert names(own) == ["iCloud+", "Dropbox"]
    assert own["items"][0]["next_renewal_on"] == "2027-01-09"
    assert own["monthly_total"]["display"] is not None

    read = {name for s in statements for name in _RELATION.findall(s)}
    outside = read - _CTES - {"users"}
    assert outside and all(name.startswith("admin_spending_") for name in outside), outside


# --- Demo data (acceptance) --------------------------------------------------------------------


def test_demo_netflix_and_icloud_show_with_their_next_renewal(
    db: Session, categories: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(overview, "today", lambda *_: DEMO_TODAY)
    demo.seed_demo(db, DEMO_PASSWORD, DEMO_TODAY)
    for spec in demo.DEMO_USERS:
        with signed_in(spec.email, DEMO_PASSWORD) as c:
            body = by_name(subs(c))
        assert {"Netflix", "iCloud+", "Dropbox"} <= set(body), sorted(body)
        assert not {"DEWA", "Etisalat", "du", "Tata Power", "Airtel"} & set(body)
        for name, day in (("Netflix", 3), ("iCloud+", 9)):
            item = body[name]
            renewal = dt.date.fromisoformat(item["next_renewal_on"])
            assert item["period"] == "monthly"
            assert item["renewal_source"] == "invoice"
            assert renewal > DEMO_TODAY and renewal.day == day
            assert item["active"] is True
        yearly = [s for s in body.values() if s["period"] == "yearly"]
        assert len(yearly) == 1 and yearly[0]["active"] is True

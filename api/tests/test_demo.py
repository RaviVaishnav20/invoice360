"""Demo data generator (S-14.1): `python -m app.demo seed` and `clear`."""

import datetime as dt
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from app import demo
from app.db import user_session
from app.matching.report import report
from app.models import Merchant, User
from app.pipeline.save import find_or_create_merchant
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in
from tests.test_categories import load_migration

TODAY = dt.date(2026, 12, 19)
PASSWORD = "demo password for tests"  # noqa: S105 - test value
USER_TABLES = (
    "batches",
    "documents",
    "invoices",
    "line_items",
    "accounts",
    "statements",
    "transactions",
    "payment_links",
)


@pytest.fixture
def categories(db: Session) -> None:
    with system_session() as system:
        load_migration().seed(system.connection())
        system.commit()


def owner_count(owner_engine: Engine, sql: str, **params: object) -> int:
    """A count that sees every user's rows (app_owner bypasses row-level security)."""
    with owner_engine.connect() as conn:
        return int(conn.execute(text(sql), params).scalar_one())


def demo_rows(owner_engine: Engine) -> dict[str, int]:
    demo_users = "SELECT id FROM users WHERE is_demo"
    counts = {
        table: owner_count(
            owner_engine,
            f"SELECT count(*) FROM {table} WHERE user_id IN ({demo_users})",  # noqa: S608 - fixed names
        )
        for table in USER_TABLES
    }
    counts["users"] = owner_count(owner_engine, "SELECT count(*) FROM users WHERE is_demo")
    counts["merchants"] = owner_count(owner_engine, "SELECT count(*) FROM merchants WHERE is_demo")
    return counts


def test_plan_has_a_year_of_varied_spending() -> None:
    for user in demo.DEMO_USERS:
        purchases = demo.build_plan(user, TODAY).purchases
        dates = [p.date for p in purchases]
        assert min(dates) >= TODAY - dt.timedelta(days=demo.DAYS - 1)
        assert max(dates) <= TODAY
        assert len({(d.year, d.month) for d in dates}) >= 12

        currencies = {p.shop.currency for p in purchases}
        assert {"AED", "INR", "USD"} <= currencies
        assert {"AE", "IN"} <= {p.shop.country for p in purchases}

        # Groceries every 2-4 days, except around a trip abroad.
        groceries = sorted({p.date for p in purchases if p.shop.kind == "grocery"})
        gaps = Counter((b - a).days for a, b in pairwise(groceries))
        assert set(gaps) - {2, 3, 4} <= {g for g in gaps if g > 4}
        assert sum(n for g, n in gaps.items() if g > 4) <= len(demo.TRIPS[user.home])

        # Every monthly bill comes once a month.
        utilities = Counter(
            (p.shop.name, p.date.year, p.date.month) for p in purchases if p.shop.kind == "utility"
        )
        assert set(utilities.values()) == {1}
        assert len(utilities) >= 3 * 12

        kinds = Counter(p.shop.kind for p in purchases)
        assert kinds["restaurant"] >= 50
        assert kinds["retail"] + kinds["ecommerce"] >= 3
    # The UAE user's trip to France adds euros.
    assert "EUR" in {p.shop.currency for p in demo.build_plan(demo.DEMO_USERS[0], TODAY).purchases}


def test_plan_is_the_same_each_time() -> None:
    user = demo.DEMO_USERS[0]
    first = demo.build_plan(user, TODAY).purchases
    again = demo.build_plan(user, TODAY).purchases
    assert [(p.date, p.shop, p.lines) for p in first] == [(p.date, p.shop, p.lines) for p in again]


def test_seed_creates_demo_users_with_a_year_of_invoices(
    db: Session, categories: None, owner_engine: Engine
) -> None:
    seeded = demo.seed_demo(db, PASSWORD, TODAY)

    users = db.scalars(select(User).where(User.is_demo.is_(True))).all()
    assert sorted(u.email for u in users) == sorted(u.email for u in demo.DEMO_USERS)
    assert seeded.users == 2
    assert seeded.invoices > 2 * 150
    assert owner_count(owner_engine, "SELECT count(*) FROM llm_calls") == 0  # no AI

    with owner_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT i.currency, i.grand_total, i.fx_rate, i.grand_total_aed, d.status, "
                "i.validation->>'passed' AS passed FROM invoices i "
                "JOIN documents d ON d.id = i.document_id"
            )
        ).all()
        uncategorised = conn.execute(
            text("SELECT count(*) FROM line_items WHERE category_id IS NULL")
        ).scalar_one()
        natures = {
            n for (n,) in conn.execute(text("SELECT DISTINCT purchase_nature FROM line_items"))
        }
    assert len(rows) == seeded.invoices
    assert uncategorised == 0
    assert {"consumable", "durable", "dining", "service", "travel"} <= natures

    for currency, total, rate, total_aed, status, passed in rows:
        assert rate is not None and total_aed is not None
        assert total_aed == (total * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if currency == "AED":
            assert rate == 1
        # Only the deliberately wrong totals need review.
        assert (status == "needs_review") == (passed == "false")
    needs_review = sum(1 for row in rows if row.status == "needs_review")
    assert needs_review == seeded.needs_review
    assert 0 < needs_review <= seeded.invoices // demo.WRONG_TOTAL_EVERY + 2


def test_accessories_are_consumable_and_laptops_durable(
    db: Session, categories: None, owner_engine: Engine
) -> None:
    demo.seed_demo(db, PASSWORD, TODAY)
    with owner_engine.connect() as conn:
        found: dict[str, str] = dict(
            conn.execute(
                text(
                    "SELECT description_raw, purchase_nature FROM line_items WHERE "
                    "description_raw IN ('20W USB-C CHARGER', 'MACBOOK AIR 13 M3 16GB')"
                )
            ).all()
        )
    assert found == {"20W USB-C CHARGER": "consumable", "MACBOOK AIR 13 M3 16GB": "durable"}


def test_seed_twice_then_clear_leaves_no_demo_rows(
    db: Session, categories: None, owner_engine: Engine
) -> None:
    real = make_user(db)
    first = demo.seed_demo(db, PASSWORD, TODAY)
    again = demo.seed_demo(db, PASSWORD, TODAY)
    assert again.invoices == first.invoices
    assert (again.transactions, again.payment_links) == (first.transactions, first.payment_links)
    assert demo_rows(owner_engine)["transactions"] == first.transactions
    assert demo_rows(owner_engine)["invoices"] == first.invoices  # replaced, not added

    assert demo.clear_demo(db) == 2
    assert set(demo_rows(owner_engine).values()) == {0}
    for table in USER_TABLES:
        assert owner_count(owner_engine, f"SELECT count(*) FROM {table}") == 0  # noqa: S608
    assert owner_count(owner_engine, "SELECT count(*) FROM merchants") == 0
    assert db.scalars(select(User.email)).all() == [real.email]


@pytest.mark.parametrize("today", [TODAY, dt.date(2026, 7, 2), dt.date(2027, 3, 31)])
def test_the_demo_months_card_paid_invoices_link_to_their_charges(
    db: Session, categories: None, today: dt.date
) -> None:
    """S-28.1's acceptance: at least 90% of the demo month's card-paid invoices link
    automatically, and no link is wrong (each charge names its invoice in `reference`)."""
    seeded = demo.seed_demo(db, PASSWORD, today)
    assert seeded.transactions > 0
    month = (today.replace(day=1) - dt.timedelta(days=1)).replace(day=1)
    for user in db.scalars(select(User).where(User.is_demo.is_(True))).all():
        with user_session(user.id) as scoped:
            found = report(scoped, user.id)
        assert found.month == month
        assert found.card_paid >= 10, user.email
        assert found.wrong == 0, user.email
        assert found.linked >= Decimal("0.9") * found.card_paid, (user.email, found.lines)


def test_clear_keeps_a_demo_merchant_a_real_invoice_uses(
    db: Session, categories: None, owner_engine: Engine
) -> None:
    real = make_user(db)
    demo.seed_demo(db, PASSWORD, TODAY)
    with user_session(real.id) as scoped:
        reused = find_or_create_merchant(scoped, "CARREFOUR HYPERMARKET", "AE", None)
        scoped.commit()

    demo.clear_demo(db)
    kept = db.scalars(select(Merchant)).all()
    assert [(m.id, m.is_demo) for m in kept] == [(reused, False)]


def test_seed_refuses_a_real_account_with_a_demo_email(db: Session, categories: None) -> None:
    make_user(db, email=demo.DEMO_USERS[0].email)
    with pytest.raises(ValueError, match="real account"):
        demo.seed_demo(db, PASSWORD, TODAY)
    assert db.scalars(select(User).where(User.is_demo.is_(True))).first() is None


def test_seed_needs_a_password(db: Session) -> None:
    with pytest.raises(ValueError, match=demo.DEMO_PASSWORD_ENV):
        demo.seed_demo(db, "short", TODAY)


def test_demo_user_signs_in_and_sees_only_their_invoices(
    db: Session, categories: None, owner_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(demo.DEMO_PASSWORD_ENV, PASSWORD)
    assert demo.main(["seed"]) == 0
    for spec in demo.DEMO_USERS:
        own = owner_count(
            owner_engine,
            "SELECT count(*) FROM invoices i JOIN users u ON u.id = i.user_id "
            "WHERE u.email = :email",
            email=spec.email,
        )
        client = signed_in(spec.email, PASSWORD)
        try:
            listed = client.get("/invoices", params={"limit": 5})
            assert listed.status_code == 200, listed.text
            body = listed.json()
            assert body["total"] == own
            assert body["display_currency"] == spec.display_currency
            assert body["needs_review_count"] > 0
        finally:
            client.close()
    assert demo.main(["clear"]) == 0
    assert db.scalars(select(User).where(User.is_demo.is_(True))).first() is None

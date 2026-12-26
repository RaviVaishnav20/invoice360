"""Products bought often (S-19.2, S-34.16, architecture §11). No AI is called."""

import datetime as dt
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from app import demo
from app.categorise.nature import refresh_invoice_natures
from app.db import user_session
from app.models import (
    Document,
    DocumentStatus,
    Invoice,
    LineItem,
    Product,
    PurchaseNature,
    RecurringProduct,
    User,
)
from app.products import recurring as recurring_module
from app.products.__main__ import main as products_cli
from app.products.recurring import detect_all, detect_for_user, is_regular, pattern, window_start
from app.registry.admin import system_session
from tests.helpers import make_user
from tests.isolation import assert_isolated
from tests.test_demo import PASSWORD
from tests.test_demo import TODAY as DEMO_TODAY
from tests.test_demo import categories as categories

START = dt.date(2026, 1, 1)
TODAY = dt.date(2026, 6, 30)  # the window runs from START
CV = Decimal("0.5")


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recurring_module, "utc_today", lambda: TODAY)


def regular(days: list[dt.date], max_cv: Decimal = CV) -> bool:
    found = pattern(days, 3)
    assert found is not None
    return is_regular(found.gap_cv, max_cv)


def days(*offsets: int) -> list[dt.date]:
    return [START + dt.timedelta(days=n) for n in offsets]


def every(gap: int, times: int) -> list[dt.date]:
    return days(*(gap * i for i in range(times)))


# --- detection on crafted histories ------------------------------------------------------------


def test_regular_purchases_are_recurring() -> None:
    found = pattern(every(3, 10), 3)
    assert found is not None
    assert found.purchases == 10
    assert found.avg_gap_days == Decimal("3.00")
    assert found.gap_cv == Decimal("0.000")
    assert (found.first, found.last) == (START, START + dt.timedelta(days=27))


def test_gaps_of_two_to_four_days_are_recurring_about_every_three() -> None:
    found = pattern(days(0, 2, 5, 9, 12, 14, 17, 21, 24, 26), 3)
    assert found is not None
    assert found.avg_gap_days == Decimal("2.89")
    assert found.gap_cv < Decimal("0.3")


def test_three_purchases_are_enough_and_two_are_not() -> None:
    assert pattern(every(30, 3), 3) is not None
    assert pattern(every(30, 2), 3) is None
    assert pattern(every(30, 1), 3) is None
    assert pattern([], 3) is None


def test_the_setting_can_ask_for_more_purchases() -> None:
    assert pattern(every(7, 4), 5) is None
    assert pattern(every(7, 5), 5) is not None


def test_purchases_on_the_same_day_count_once() -> None:
    assert pattern(days(0, 0, 0, 5, 5), 3) is None  # two days only
    found = pattern(days(0, 0, 7, 14, 14), 3)
    assert found is not None
    assert (found.purchases, found.avg_gap_days) == (3, Decimal("7.00"))


def test_irregular_purchases_are_bought_often_without_a_rhythm() -> None:
    # Online orders when they come: gaps 2, 60, 5, 100 (S-34.16).
    found = pattern(days(0, 2, 62, 67, 167), 3)
    assert found is not None
    assert found.purchases == 5
    assert not is_regular(found.gap_cv, CV)


def test_one_long_break_in_a_regular_habit_keeps_its_rhythm() -> None:
    # Every 3 days, with one 10-day trip away.
    habit = [*every(3, 20)]
    after = [habit[-1] + dt.timedelta(days=10 + 3 * i) for i in range(20)]
    assert regular([*habit, *after])


def test_the_rhythm_limit_is_strict() -> None:
    # Gaps 1 and 3: mean 2, standard deviation 1, coefficient of variation exactly 0.5.
    assert not regular(days(0, 1, 4), Decimal("0.5"))
    assert regular(days(0, 1, 4), Decimal("0.51"))


def test_the_window_is_this_month_and_the_five_before() -> None:
    assert window_start(dt.date(2026, 6, 30)) == dt.date(2026, 1, 1)
    assert window_start(dt.date(2026, 12, 26)) == dt.date(2026, 7, 1)
    assert window_start(dt.date(2027, 2, 1)) == dt.date(2026, 9, 1)


# --- the job, on the database ------------------------------------------------------------------


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


def product(name: str) -> uuid.UUID:
    with system_session() as db:
        row = Product(key=name.casefold(), name=name)
        db.add(row)
        db.commit()
        return row.id


def buy(
    user_id: uuid.UUID,
    product_id: uuid.UUID | None,
    on: dt.date | None,
    *,
    nature: PurchaseNature | None = PurchaseNature.DURABLE,
    status: DocumentStatus = DocumentStatus.PROCESSED,
    counts: bool = True,
    line_total: str = "10.00",
    uploaded: dt.datetime | None = None,
) -> uuid.UUID:
    """One invoice with one line of `product_id`, dated `on`. Returns the line's id."""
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
            date=on,
            country="AE",
            currency="AED",
            grand_total=Decimal(line_total),
            grand_total_aed=Decimal(line_total),
            fx_rate=Decimal(1),
            counts_in_totals=counts,
        )
        db.add(invoice)
        db.flush()
        line = LineItem(
            user_id=user_id,
            invoice_id=invoice.id,
            line_no=1,
            description_raw="item",
            line_total=Decimal(line_total),
            product_id=product_id,
            purchase_nature=nature.value if nature else None,
        )
        db.add(line)
        db.commit()
        return line.id


def detect(user_id: uuid.UUID, today: dt.date | None = None) -> tuple[int, int, int, int]:
    """Detect as of `today`, by default the pinned `utc_today`."""
    with user_session(user_id) as db:
        result = detect_for_user(db, user_id, today)
        db.commit()
    return result.recurring, result.added, result.removed, result.lines_changed


def recurring(user_id: uuid.UUID) -> dict[uuid.UUID, tuple[int, Decimal]]:
    with user_session(user_id) as db:
        rows = db.scalars(select(RecurringProduct)).all()
        return {r.product_id: (r.purchases, r.avg_gap_days) for r in rows}


def natures(user_id: uuid.UUID) -> dict[uuid.UUID, str | None]:
    with user_session(user_id) as db:
        return dict(db.execute(select(LineItem.id, LineItem.purchase_nature)).all())


def test_job_marks_recurring_products_and_their_lines(asha: User) -> None:
    milk, laptop = product("Milk"), product("Laptop")
    milk_lines = [buy(asha.id, milk, d, nature=PurchaseNature.DURABLE) for d in every(3, 6)]
    laptop_line = buy(asha.id, laptop, START)

    assert detect(asha.id) == (1, 1, 0, 6)
    assert recurring(asha.id) == {milk: (6, Decimal("3.00"))}
    found = natures(asha.id)
    assert {found[line] for line in milk_lines} == {"consumable"}
    assert found[laptop_line] == "durable"

    # Running again changes nothing and adds no rows.
    assert detect(asha.id) == (1, 0, 0, 0)
    assert recurring(asha.id) == {milk: (6, Decimal("3.00"))}


def test_job_updates_and_removes_rows(asha: User) -> None:
    milk = product("Milk")
    for d in every(3, 4):
        buy(asha.id, milk, d)
    detect(asha.id)
    buy(asha.id, milk, START + dt.timedelta(days=12))
    assert detect(asha.id) == (1, 0, 0, 1)
    assert recurring(asha.id) == {milk: (5, Decimal("3.00"))}

    # Six months on, those purchases are out of the window: no longer bought often.
    assert detect(asha.id, dt.date(2026, 7, 1))[:3] == (0, 0, 1)
    assert recurring(asha.id) == {}


def test_products_bought_on_three_days_at_irregular_gaps_are_bought_often(asha: User) -> None:
    # S-34.16 acceptance: noon orders 2, 40 and 75 days apart; the old rule left them out.
    tomato = product("Tomato")
    lines = [buy(asha.id, tomato, d) for d in days(0, 2, 42, 117)]
    assert detect(asha.id) == (1, 1, 0, 4)
    with user_session(asha.id) as db:
        row = db.scalars(select(RecurringProduct)).one()
    assert row.purchases == 4
    assert not is_regular(row.gap_cv, CV)
    assert {natures(asha.id)[line] for line in lines} == {"consumable"}


def test_purchases_before_the_window_dont_count(asha: User) -> None:
    milk = product("Milk")
    for d in (dt.date(2025, 12, 20), dt.date(2025, 12, 27), START):
        buy(asha.id, milk, d)
    assert detect(asha.id)[0] == 0  # one day in the window
    buy(asha.id, milk, START + dt.timedelta(days=7))
    buy(asha.id, milk, TODAY + dt.timedelta(days=1))  # after today: not yet
    assert detect(asha.id)[0] == 0
    buy(asha.id, milk, START + dt.timedelta(days=14))
    assert detect(asha.id)[0] == 1
    assert recurring(asha.id) == {milk: (3, Decimal("7.00"))}


def test_a_processed_document_updates_the_products_bought_often(asha: User) -> None:
    from app.pipeline import tasks

    milk = product("Milk")
    for d in every(5, 3):
        buy(asha.id, milk, d)
    assert recurring(asha.id) == {}
    tasks._finished(str(asha.id), str(uuid.uuid4()))
    assert set(recurring(asha.id)) == {milk}


def test_only_counted_purchases_are_used(asha: User) -> None:
    milk = product("Milk")
    buy(asha.id, milk, days(0)[0])
    buy(asha.id, milk, days(3)[0])
    # None of these is a purchase: a failed document, one not counted, a refund line.
    buy(asha.id, milk, days(6)[0], status=DocumentStatus.FAILED)
    buy(asha.id, milk, days(6)[0], counts=False)
    buy(asha.id, milk, days(6)[0], line_total="-10.00")
    buy(asha.id, None, days(6)[0])  # no product
    assert detect(asha.id)[0] == 0

    # An invoice without a date counts on the day it was uploaded; one needing review counts.
    uploaded = dt.datetime.combine(days(6)[0], dt.time(23, 0), tzinfo=dt.UTC)
    buy(asha.id, milk, None, status=DocumentStatus.NEEDS_REVIEW, uploaded=uploaded)
    assert detect(asha.id)[0] == 1
    assert recurring(asha.id) == {milk: (3, Decimal("3.00"))}


def test_users_are_detected_separately(asha: User, db: Session) -> None:
    ben = make_user(db, email="ben@example.com", name="Ben")
    milk = product("Milk")
    for d in every(3, 2):
        buy(asha.id, milk, d)
    for d in every(3, 2):
        buy(ben.id, milk, d + dt.timedelta(days=1))
    run = detect_all()
    assert (run.users, run.recurring) == (2, 0)  # each has two purchases: not three together
    assert recurring(asha.id) == recurring(ben.id) == {}

    buy(ben.id, milk, START + dt.timedelta(days=7))
    run = detect_all()
    assert (run.recurring, run.added) == (1, 1)
    assert recurring(asha.id) == {}
    assert set(recurring(ben.id)) == {milk}


def test_working_out_purchase_types_again_keeps_recurring_lines_consumable(
    asha: User, categories: None
) -> None:
    # Socks are under Fashion, whose default is durable; bought every week they're consumable.
    socks = product("Socks")
    with user_session(asha.id) as db:
        fashion = db.execute(text("SELECT id FROM categories WHERE name = 'Fashion'")).scalar_one()
    lines = [buy(asha.id, socks, d) for d in every(7, 3)]
    with user_session(asha.id) as db:
        db.execute(text("UPDATE line_items SET category_id = :c"), {"c": fashion})
        db.commit()
    assert detect(asha.id)[3] == 3
    with user_session(asha.id) as db:
        invoice_id = db.scalar(select(LineItem.invoice_id).where(LineItem.id == lines[0]))
        assert invoice_id is not None
        refresh_invoice_natures(db, asha.id, invoice_id)
        db.commit()
    assert natures(asha.id)[lines[0]] == "consumable"


def test_cli_runs_the_job(asha: User, capsys: pytest.CaptureFixture[str]) -> None:
    milk = product("Milk")
    for d in every(3, 3):
        buy(asha.id, milk, d)
    assert products_cli(["recurring"]) == 0
    assert "1 recurring product(s) for 1 user(s)" in capsys.readouterr().out


def test_job_is_scheduled_nightly() -> None:
    from app.products import tasks
    from app.worker import celery_app

    schedule = celery_app.conf.beat_schedule["detect-recurring"]
    assert schedule["task"] == tasks.TASK_NAME
    assert schedule["options"] == {"queue": "maintenance"}
    assert tasks.TASK_NAME in celery_app.tasks


def test_recurring_products_are_isolated(clean_state: None) -> None:
    def make_row(db: Session, user_id: uuid.UUID) -> uuid.UUID:
        row = RecurringProduct(
            user_id=user_id,
            product_id=product(f"Milk {user_id}"),
            purchases=3,
            avg_gap_days=Decimal("3.00"),
            gap_cv=Decimal("0.100"),
            first_bought_on=START,
            last_bought_on=START + dt.timedelta(days=6),
        )
        db.add(row)
        db.flush()
        return row.id

    assert_isolated("recurring_products", make_row)


# --- demo data (acceptance) --------------------------------------------------------------------


def test_demo_milk_is_recurring_about_every_three_days_and_a_laptop_is_not(
    db: Session, categories: None, owner_engine: Engine
) -> None:
    seeded = demo.seed_demo(db, PASSWORD, DEMO_TODAY)
    assert seeded.recurring >= 2
    with owner_engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT u.email, p.name, r.avg_gap_days, r.gap_cv FROM recurring_products r "
                "JOIN products p ON p.id = r.product_id JOIN users u ON u.id = r.user_id"
            )
        ).all()
        milk_natures = {
            n
            for (n,) in conn.execute(
                text("SELECT DISTINCT purchase_nature FROM line_items WHERE description_raw = :d"),
                {"d": "ALMARAI FRESH MILK 2L"},
            )
        }
        laptops = conn.execute(
            text(
                "SELECT l.purchase_nature, l.product_id IN (SELECT product_id FROM "
                "recurring_products) FROM line_items l WHERE description_raw LIKE '%MACBOOK%' "
                "OR description_raw LIKE '%THINKPAD%'"
            )
        ).all()
    milk = {email: gap for email, name, gap, _ in rows if "milk" in name.casefold()}
    assert set(milk) == {u.email for u in demo.DEMO_USERS}
    for gap in milk.values():
        assert Decimal("2.5") <= gap <= Decimal("3.5")
    assert milk_natures == {"consumable"}
    assert laptops and all(nature == "durable" and not rec for nature, rec in laptops)
    names = " ".join(name.casefold() for _, name, _, _ in rows)
    assert "macbook" not in names and "thinkpad" not in names

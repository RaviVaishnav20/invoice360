"""The Accounts tab and "Paid from" (S-29.2, architecture §12).

Each scenario writes a user's accounts, statement rows and invoices straight to the database (as
`tests.test_spend_ledger` does) and reads `GET /accounts/summary` and `GET /accounts/paid-from`:
who paid each line of spend, per-account spend, income, balances, fees and money moved; the card
due date and its reminder; the demo's figures; and each user seeing only their own. No test calls
an AI service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from app import demo
from app.accounts import reminders as card_reminders
from app.accounts.summary import CardDue
from app.assets.reminders import remind_all
from app.db import user_session
from app.demo_statements import last_full_month
from app.models import Account, Invoice, Notification, Statement, TransferPair, User
from app.overview import service as overview_service
from tests.helpers import make_user, signed_in
from tests.test_demo import PASSWORD as DEMO_PASSWORD
from tests.test_overview import add_invoice
from tests.test_spend_ledger import CREDIT, DEC, Books, link, tree  # noqa: F401 - fixture

D = Decimal
TODAY = dt.date(2026, 12, 15)
NOV = dt.date(2026, 11, 20)
RANGE = {"date_from": "2026-11-01", "date_to": "2026-12-31"}


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview_service, "today", lambda *_: TODAY)


@pytest.fixture
def asha(db: Session, tree: None) -> User:  # noqa: F811
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def paid_from(client: TestClient, **params: Any) -> dict[str, str]:
    """Slice name → AED."""
    response = client.get("/accounts/paid-from", params=params or RANGE)
    assert response.status_code == 200, response.text
    return {s["name"]: s["amount"]["aed"] for s in response.json()["items"]}


def paid_from_items(client: TestClient) -> list[dict[str, Any]]:
    response = client.get("/accounts/paid-from", params=RANGE)
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


def summaries(client: TestClient, **params: Any) -> dict[str, dict[str, Any]]:
    """Account id → its summary."""
    response = client.get("/accounts/summary", params=params or RANGE)
    assert response.status_code == 200, response.text
    return {a["account_id"]: a for a in response.json()["accounts"]}


def nickname(user_id: uuid.UUID, account_id: uuid.UUID, name: str) -> None:
    with user_session(user_id) as db:
        db.execute(update(Account).where(Account.id == account_id).values(nickname=name))
        db.commit()


def cash_invoice(user_id: uuid.UUID, total: str) -> uuid.UUID:
    invoice_id = add_invoice(user_id, date=DEC, total=total)
    with user_session(user_id) as db:
        db.execute(update(Invoice).where(Invoice.id == invoice_id).values(payment_method="cash"))
        db.commit()
    return invoice_id


# --- who paid ----------------------------------------------------------------------------------


def test_paid_from_splits_spend_by_who_paid_and_adds_up_to_the_overview(
    asha: User, client: TestClient
) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    bank = books.account("current")
    nickname(asha.id, card, "Travel card")
    nickname(asha.id, bank, "Salary")
    # One invoice paid two ways, a cash receipt, an invoice no statement shows, and a charge with
    # no invoice.
    split = add_invoice(asha.id, date=DEC, total="300.00")
    link(asha.id, split, books.row(card, "200.00", merchant="Sharaf DG"), "200.00")
    link(asha.id, split, books.row(bank, "100.00", merchant="Sharaf DG"), "100.00")
    cash_invoice(asha.id, "50.00")
    add_invoice(asha.id, date=DEC, total="70.00")
    books.row(card, "40.00", merchant="Emarat")

    found = paid_from(client)
    assert found == {
        "Travel card ••1000": "240.00",
        "Salary ••1001": "100.00",
        "Not linked to an account": "70.00",
        "Cash": "50.00",
    }
    overview = client.get("/overview", params=RANGE).json()
    assert sum(D(v) for v in found.values()) == D(overview["cards"]["in_range"]["aed"])

    accounts = summaries(client)
    assert accounts[str(card)]["spend_aed"] == "240.00"
    assert accounts[str(bank)]["spend_aed"] == "100.00"
    assert accounts[str(card)]["this_month_aed"] == "240.00"


def test_an_unlinked_invoice_after_the_newest_statement_has_no_statement_yet(
    asha: User, client: TestClient
) -> None:
    """S-35.8: only what a statement could already have shown is "to fix"."""
    # No statement at all: nothing could show what paid it.
    add_invoice(asha.id, date=DEC, total="70.00")
    found = {s["key"]: (s["name"], s["amount"]["aed"]) for s in paid_from_items(client)}
    assert found == {"awaiting": ("No statement yet", "70.00")}

    books = Books(asha.id)
    card = books.account("credit_card")
    books.row(card, "40.00", merchant="Emarat", day=DEC - dt.timedelta(days=5))
    add_invoice(asha.id, date=DEC - dt.timedelta(days=9), total="30.00")
    found = {s["key"]: (s["name"], s["amount"]["aed"]) for s in paid_from_items(client)}
    # The statement reaches 5 days before DEC: the older invoice is unmatched, the newer waits.
    assert found["unlinked"] == ("Not linked to an account", "30.00")
    assert found["awaiting"] == ("No statement yet", "70.00")

    # A statement whose period ends later moves the line.
    with user_session(asha.id) as db:
        db.execute(
            update(Statement).where(Statement.id == books.statements[card]).values(period_end=DEC)
        )
        db.commit()
    found = {s["key"]: (s["name"], s["amount"]["aed"]) for s in paid_from_items(client)}
    assert found["unlinked"] == ("Not linked to an account", "100.00")
    assert "awaiting" not in found


def test_an_invoice_paid_in_another_currency_counts_what_the_card_was_charged(
    asha: User, client: TestClient
) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    invoice = add_invoice(asha.id, date=DEC, total="100.00", currency="USD", aed="367.30")
    link(asha.id, invoice, books.row(card, "375.00", merchant="Apple"), "375.00")

    assert paid_from(client) == {"Emirates NBD credit card ••1000": "375.00"}
    figures = summaries(client)[str(card)]
    assert figures["spend_aed"] == "375.00"
    assert figures["fees"]["fx_aed"] == "7.70"  # the ledger's FX and bank fees


def test_paid_from_follows_the_overview_filters(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    books.row(card, "40.00", merchant="Emarat", day=NOV)
    books.row(card, "60.00", merchant="Emarat")
    assert paid_from(client, date_from="2026-12-01", date_to="2026-12-31") == {
        "Emirates NBD credit card ••1000": "60.00"
    }
    assert paid_from(client, country="IN") == {}


def test_a_bad_range_is_refused(client: TestClient) -> None:
    for path in ("/accounts/summary", "/accounts/paid-from"):
        response = client.get(path, params={"date_from": "2026-12-02", "date_to": "2026-12-01"})
        assert response.status_code == 400


# --- per account -------------------------------------------------------------------------------


def test_fees_interest_and_fx_fees_are_each_counted_once(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    books.row(card, "52.50", "fee", category_name="Bank and transfer fees")
    books.row(card, "37.85", "interest", category_name="Bank and transfer fees")
    # A purchase abroad and the bank's fee row for it, noted on the purchase as its `fx_fee`.
    books.row(
        card,
        "367.30",
        merchant="Amazon",
        foreign_amount=D("100.00"),
        foreign_currency="USD",
        fx_fee=D("9.18"),
    )
    books.row(card, "9.18", "fee", category_name="Bank and transfer fees")

    fees = summaries(client)[str(card)]["fees"]
    assert fees == {"bank_aed": "52.50", "interest_aed": "37.85", "fx_aed": "9.18"}


def test_income_and_spend_per_month(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    bank = books.account("current")
    books.row(bank, "22000.00", "salary", direction=CREDIT, day=NOV)
    books.row(bank, "120.00", merchant="Carrefour", day=NOV)
    books.row(bank, "80.00", merchant="Carrefour")

    months = summaries(client)[str(bank)]["months"]
    assert months == [
        {"month": "2026-11", "spend_aed": "120.00", "income_aed": "22000.00"},
        {"month": "2026-12", "spend_aed": "80.00", "income_aed": "0.00"},
    ]


def test_the_balance_trend_takes_each_months_last_printed_balance(
    asha: User, client: TestClient
) -> None:
    books = Books(asha.id)
    bank = books.account("current")
    books.row(bank, "100.00", day=dt.date(2026, 11, 3), balance_after=D("900.00"))
    books.row(bank, "50.00", day=dt.date(2026, 11, 25), balance_after=D("850.00"))
    books.row(bank, "25.00", day=dt.date(2026, 12, 2), balance_after=D("825.00"))
    with user_session(asha.id) as db:  # a closing balance printed on the statement's last day
        db.execute(
            update(Statement)
            .where(Statement.account_id == bank)
            .values(period_end=dt.date(2026, 12, 10), closing_balance=D("810.00"))
        )
        db.commit()

    balances = summaries(client)[str(bank)]["balances"]
    assert [(b["month"], b["on"], b["balance"]) for b in balances] == [
        ("2026-11", "2026-11-25", "850.00"),
        ("2026-12", "2026-12-10", "810.00"),
    ]
    assert summaries(client)[str(bank)]["card_due"] is None


def test_a_statement_printed_newest_first_ends_on_its_first_row(
    asha: User, client: TestClient
) -> None:
    books = Books(asha.id)
    bank = books.account("current")
    books.row(bank, "25.00", day=dt.date(2026, 12, 9), balance_after=D("700.00"))
    books.row(bank, "75.00", day=dt.date(2026, 12, 1), balance_after=D("725.00"))
    balances = summaries(client)[str(bank)]["balances"]
    assert [(b["month"], b["balance"]) for b in balances] == [("2026-12", "700.00")]


def test_credit_cards_have_no_balance_trend(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    books.row(card, "25.00", balance_after=D("700.00"))
    assert summaries(client)[str(card)]["balances"] == []


def test_money_moved_between_own_accounts(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    bank = books.account("current")
    card = books.account("credit_card")
    nickname(asha.id, bank, "Salary")
    nickname(asha.id, card, "Travel card")
    debit = books.row(bank, "4000.00", "card_payment")
    credit = books.row(card, "4000.00", "card_payment", direction=CREDIT)
    with user_session(asha.id) as db:
        db.add(
            TransferPair(
                user_id=asha.id, debit_txn_id=debit, credit_txn_id=credit, kind="card_payment"
            )
        )
        db.commit()

    accounts = summaries(client)
    assert accounts[str(bank)]["moved"] == [
        {
            "account_id": str(card),
            "name": "Travel card ••1001",
            "sent_aed": "4000.00",
            "received_aed": "0.00",
            "count": 1,
            "cost_aed": "0.00",
        }
    ]
    assert accounts[str(card)]["moved"][0]["received_aed"] == "4000.00"
    assert accounts[str(card)]["moved"][0]["name"] == "Salary ••1000"
    assert accounts[str(bank)]["spend_aed"] == "0.00"  # moved, not spent


def test_archived_accounts_are_left_out(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    bank = books.account("current")
    with user_session(asha.id) as db:
        db.execute(update(Account).where(Account.id == bank).values(status="archived"))
        db.commit()
    assert summaries(client) == {}


# --- card due and its reminder -----------------------------------------------------------------


DUE = dt.date(2026, 12, 25)


def card_with_due(
    user_id: uuid.UUID, total: str = "4210.50", minimum: str | None = "210.00"
) -> tuple[Books, uuid.UUID]:
    books = Books(user_id)
    card = books.account("credit_card")
    nickname(user_id, card, "Demo Visa")
    with user_session(user_id) as db:
        db.execute(
            update(Statement)
            .where(Statement.account_id == card)
            .values(
                account_type="credit_card",
                statement_date=dt.date(2026, 11, 30),
                due_date=DUE,
                total_due=D(total),
                minimum_due=D(minimum) if minimum else None,
                credit_limit=D("30000.00"),
            )
        )
        db.commit()
    return books, card


def notifications(user_id: uuid.UUID) -> list[Notification]:
    with user_session(user_id) as db:
        return list(db.scalars(select(Notification).where(Notification.user_id == user_id)))


def test_the_card_due_shows_on_the_tab(asha: User, client: TestClient) -> None:
    _, card = card_with_due(asha.id)
    due = summaries(client)[str(card)]["card_due"]
    assert due["due_date"] == "2026-12-25"
    assert (due["total_due"], due["total_due_aed"]) == ("4210.50", "4210.50")
    assert (due["minimum_due"], due["credit_limit"]) == ("210.00", "30000.00")
    assert due["is_paid"] is False


def test_a_due_date_reminder_fires_3_days_before_and_once(asha: User) -> None:
    _, card = card_with_due(asha.id)
    assert remind_all(DUE - dt.timedelta(days=4)).sent == 0
    assert remind_all(DUE - dt.timedelta(days=3)).sent == 1
    assert remind_all(DUE - dt.timedelta(days=2)).sent == 0  # sent before
    [sent] = notifications(asha.id)
    assert sent.title == "Card payment due in 3 days: Demo Visa ••1000"
    assert sent.body == "Pay AED 4,210.50 (minimum AED 210.00) by 25 Dec 2026."
    assert sent.link == f"/accounts?account={card}"


@pytest.mark.parametrize(
    ("days_left", "when"), [(1, "tomorrow"), (0, "today")], ids=["tomorrow", "today"]
)
def test_a_missed_run_still_reminds_until_the_due_date(
    asha: User, days_left: int, when: str
) -> None:
    card_with_due(asha.id)
    assert remind_all(DUE - dt.timedelta(days=days_left)).sent == 1
    assert notifications(asha.id)[0].title.startswith(f"Card payment due {when}:")
    assert remind_all(DUE + dt.timedelta(days=1)).sent == 0


def test_a_paid_card_gets_no_reminder(asha: User, client: TestClient) -> None:
    books, card = card_with_due(asha.id)
    books.row(card, "4210.50", "card_payment", direction=CREDIT, day=dt.date(2026, 12, 20))
    assert summaries(client)[str(card)]["card_due"]["is_paid"] is True
    assert remind_all(DUE - dt.timedelta(days=3)).sent == 0


def test_the_reminder_can_be_turned_off(asha: User, client: TestClient) -> None:
    card_with_due(asha.id)
    assert client.get("/auth/me").json()["notify_card_due"] is True
    response = client.patch("/auth/me", json={"notify_card_due": False})
    assert response.status_code == 200, response.text
    assert response.json()["notify_card_due"] is False
    assert remind_all(DUE - dt.timedelta(days=3)).sent == 0


def test_the_reminder_shows_aed_first_for_a_card_in_another_currency() -> None:
    account = Account(id=uuid.uuid4(), bank="HDFC", type="credit_card", last4="7788")
    due = CardDue(
        account=account,
        statement_id=uuid.uuid4(),
        statement_date=dt.date(2026, 11, 30),
        due_date=DUE,
        currency="INR",
        total_due=D("42000.00"),
        minimum_due=None,
        credit_limit=None,
        paid=D(0),
    )
    reminder = card_reminders.DueReminder(due, D("1848.00"), None)
    title, body = card_reminders.message(reminder, DUE - dt.timedelta(days=3))
    assert title == "Card payment due in 3 days: HDFC credit card ••7788"
    assert body == "Pay AED 1,848.00 (INR 42,000.00) by 25 Dec 2026."


# --- the demo (the story's acceptance) ---------------------------------------------------------


DEMO_TODAY = dt.date(2026, 12, 19)


def test_the_demo_statements_give_correct_per_account_figures(
    db: Session,
    tree: None,  # noqa: F811
) -> None:
    demo.seed_demo(db, DEMO_PASSWORD, DEMO_TODAY)
    start, end = last_full_month(DEMO_TODAY)
    user = db.scalars(select(User).where(User.is_demo, User.home_country == "AE")).one()
    with user_session(user.id) as scoped:
        accounts = {a.nickname: a.id for a in scoped.scalars(select(Account))}
        card_debits = [
            s.total_debits
            for s in scoped.scalars(
                select(Statement).where(Statement.account_id == accounts["Demo Visa"])
            )
        ]
    with signed_in(user.email, DEMO_PASSWORD) as client:
        found = summaries(client, date_from=str(start), date_to=str(end))
        paid = paid_from(client, date_from=str(start), date_to=str(end))
        overview = client.get("/overview", params={"date_from": str(start), "date_to": str(end)})

    card = found[str(accounts["Demo Visa"])]
    assert card["fees"]["bank_aed"] == "52.50"
    assert card["fees"]["interest_aed"] == "37.85"
    due = card["card_due"]
    assert due["due_date"] == str(end + dt.timedelta(days=25))
    assert D(due["total_due"]) == card_debits[0]  # previous balance 4,000 paid in the month
    assert D(due["minimum_due"]) == max(
        D("100.00"), (card_debits[0] * D("0.05")).quantize(D("0.01"), rounding=ROUND_HALF_UP)
    )
    assert due["is_paid"] is False
    assert card["balances"] == []
    assert card["moved"][0]["received_aed"] == "4000.00"

    bank = found[str(accounts["Demo Current"])]
    assert [m["income_aed"] for m in bank["months"]] == ["22000.00"]
    assert bank["fees"] == {"bank_aed": "26.25", "interest_aed": "0.00", "fx_aed": "0.00"}
    assert bank["balances"][-1]["balance"] == "29473.75"  # 12,000 + 22,000 - 500 - 4,000 - 26.25
    assert bank["moved"][0]["sent_aed"] == "4000.00"

    # Every dirham of the month is paid from somewhere, and the card and bank are among them.
    total = D(overview.json()["cards"]["in_range"]["aed"])
    assert sum(D(v) for v in paid.values()) == total
    assert D(paid["Demo Visa ••4242"]) == D(card["spend_aed"])
    assert D(paid["Demo Current ••1111"]) == D(bank["spend_aed"])


def test_the_demo_cards_due_date_reminder_fires(
    db: Session,
    tree: None,  # noqa: F811
    owner_engine: Engine,
) -> None:
    demo.seed_demo(db, DEMO_PASSWORD, DEMO_TODAY)
    _, end = last_full_month(DEMO_TODAY)
    due = end + dt.timedelta(days=25)
    assert remind_all(due - dt.timedelta(days=3)).sent >= 2  # one per demo user
    with owner_engine.connect() as conn:  # every user's notifications
        found = conn.execute(select(Notification.title)).scalars().all()
    titles = [title for title in found if title.startswith("Card payment due")]
    assert titles == ["Card payment due in 3 days: Demo Visa ••4242"] * 2


# --- isolation ---------------------------------------------------------------------------------


def test_each_user_sees_only_their_own_accounts(db: Session, asha: User) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    books.row(card, "40.00", merchant="Emarat")
    ben = make_user(db, email="ben@example.com", name="Ben")
    with signed_in(ben.email) as other:
        assert summaries(other) == {}
        assert paid_from(other) == {}

"""Cross-currency transfers and exchange houses (S-27.2, architecture §10.2).

First the working days and the signals file. Then pairing saved rows across currencies: the
acceptance criteria (AED 5,000 sent, INR received 2% below the reference conversion: paired,
excluded, about AED 100 of cost), the tolerance and working-day edges, what never pairs (no
signal, no rate, a card purchase elsewhere, cash without an exchange house), the exchange-house
scenarios (a card payment there, cash taken there), a same-currency pair winning over one across
currencies, running it again, a changed rate and a lost counterpart. Last, the statement view
shows the pair and its cost.

Rates are entered by hand (AED 0.04 per INR: AED 5,000 is INR 125,000). No test calls an AI
service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.fx.rates import set_manual
from app.models import Document, Statement, Transaction, TransferPair, User
from app.registry.admin import system_session
from app.statements import tasks
from app.statements.transfers import load_remittance, mentions, refresh_pairs, working_days
from tests.helpers import make_user, signed_in
from tests.test_categories import load_migration
from tests.test_transfers import CREDIT, DEBIT, MOVED, Book, pairs, state

THU = dt.date(2026, 11, 5)  # a Thursday
AED_PER_INR = Decimal("0.04")


def day(n: int) -> dt.date:
    return THU + dt.timedelta(days=n)


def set_rate(aed_per_inr: Decimal, on: dt.date = dt.date(2026, 11, 1)) -> None:
    with system_session() as system:
        set_manual(system, "INR", on, aed_per_inr)
        system.commit()


@pytest.fixture
def rates(db: Session) -> None:
    set_rate(AED_PER_INR)


@pytest.fixture
def asha(db: Session) -> User:
    with system_session() as system:
        load_migration().seed(system.connection())
        system.commit()
    return make_user(db, email="asha@example.com", name="Asha Menon")


class Accounts:
    """Asha's ENBD current account and card in AED, and her HDFC savings account in INR."""

    def __init__(self, user: User) -> None:
        self.book = Book(user.id)
        self.current = self.book.account("current", "3301")
        self.card = self.book.account("credit_card", "4821")
        self.hdfc = self.book.account("savings", "5566", currency="INR", bank="HDFC Bank")

    def sent(self, description: str, amount: str, on: dt.date, *, card: bool = False) -> uuid.UUID:
        account = self.card if card else self.current
        (row,) = self.book.statement(account, [(description, amount, DEBIT, on)])
        return row

    def received(self, description: str, amount: str, on: dt.date) -> uuid.UUID:
        (row,) = self.book.statement(self.hdfc, [(description, amount, CREDIT, on)], currency="INR")
        return row


@pytest.fixture
def accounts(asha: User) -> Accounts:
    return Accounts(asha)


def costs(user_id: uuid.UUID) -> dict[tuple[uuid.UUID, uuid.UUID], Decimal | None]:
    with user_session(user_id) as db:
        return {
            (p.debit_txn_id, p.credit_txn_id): p.cost_aed
            for p in db.scalars(select(TransferPair).where(TransferPair.user_id == user_id))
        }


# --- Working days and the signals ---


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (THU, THU, 0),
        (THU, day(1), 1),  # Friday
        (THU, day(3), 1),  # Sunday: the weekend doesn't count
        (THU, day(4), 2),  # Monday
        (THU, day(5), 3),  # Tuesday
        (THU, day(6), 4),  # Wednesday
        (THU, day(14), 10),  # two whole weeks
        (day(2), day(4), 1),  # Saturday to Monday
    ],
)
def test_working_days(start: dt.date, end: dt.date, expected: int) -> None:
    assert working_days(start, end) == expected


def test_the_signals_file() -> None:
    signals = load_remittance(get_settings().schemas_path)
    assert mentions("INWARD REMITTANCE-REF 99812345", signals.remittance)
    assert mentions("NEFT CR AL ANSARI EXCHANGE LLC", signals.exchange_houses)
    assert mentions("POS 4821 LULU EXCHANGE KARAMA", signals.exchange_houses)
    assert mentions("WISE PAYMENTS LTD", signals.apps)
    assert not mentions("LULU HYPERMARKET", signals.exchange_houses)
    assert not mentions("OTHERWISE", signals.apps)  # whole words only
    assert not mentions(None, signals.remittance)


# --- Pairing across currencies ---


def test_aed_sent_and_inr_received_2_percent_short_pair_with_aed_100_of_cost(
    rates: None, asha: User, accounts: Accounts
) -> None:
    sent = accounts.sent("IB TRF TO HDFC XXXX5566", "5000.00", THU)
    got = accounts.received("INWARD REMITTANCE ASHA MENON", "122500.00", day(1))
    assert pairs(asha.id) == {(sent, got, "cross_currency")}
    assert costs(asha.id) == {(sent, got): Decimal("100.00")}
    assert state(asha.id, sent) == MOVED
    assert state(asha.id, got) == MOVED


@pytest.mark.parametrize(
    ("received", "cost"),
    [
        ("120000.00", Decimal("200.00")),  # 4% below: the edge, still paired
        ("119999.99", None),  # just past it
        ("130000.00", Decimal("0.00")),  # 4% above: paired, and it cost nothing
        ("130000.01", None),
    ],
)
def test_the_tolerance_edges(
    rates: None, asha: User, accounts: Accounts, received: str, cost: Decimal | None
) -> None:
    sent = accounts.sent("IB TRF", "5000.00", THU)
    got = accounts.received("INWARD REMITTANCE", received, THU)
    assert costs(asha.id) == ({(sent, got): cost} if cost is not None else {})


@pytest.mark.parametrize(
    ("arrives", "paired"),
    [
        (day(0), True),
        (day(5), True),  # Tuesday: 3 working days after Thursday
        (day(6), False),  # Wednesday: 4
        (day(-1), False),  # before it was sent
    ],
)
def test_the_working_day_edges(
    rates: None, asha: User, accounts: Accounts, arrives: dt.date, paired: bool
) -> None:
    sent = accounts.sent("IB TRF", "5000.00", THU)
    got = accounts.received("INWARD REMITTANCE", "125000.00", arrives)
    assert pairs(asha.id) == ({(sent, got, "cross_currency")} if paired else set())


def test_the_settings_change_the_edges(
    monkeypatch: pytest.MonkeyPatch, rates: None, asha: User, accounts: Accounts
) -> None:
    monkeypatch.setenv("TRANSFER_FX_TOLERANCE", "0.01")
    monkeypatch.setenv("TRANSFER_FX_MAX_WORKING_DAYS", "1")
    get_settings.cache_clear()
    try:
        accounts.sent("IB TRF", "5000.00", THU)
        accounts.received("INWARD REMITTANCE", "122500.00", day(1))  # 2% short
        accounts.sent("IB TRF", "4000.00", THU)
        accounts.received("INWARD REMITTANCE", "100000.00", day(4))  # 2 working days
        assert pairs(asha.id) == set()
    finally:
        get_settings.cache_clear()


def test_never_paired_across_currencies(asha: User, accounts: Accounts) -> None:
    accounts.sent("IB TRF", "1000.00", THU)  # no rate yet: nothing pairs
    accounts.received("INWARD REMITTANCE", "25000.00", THU)
    assert pairs(asha.id) == set()

    set_rate(AED_PER_INR)
    with user_session(asha.id) as db:
        refresh_pairs(db, asha.id)
        db.commit()
    first = pairs(asha.id)
    assert len(first) == 1  # with a rate, the same rows pair

    accounts.sent("IB TRF", "2000.00", THU)  # no signal on either side
    accounts.received("NEFT CR", "50000.00", THU)
    accounts.sent("AMAZON MARKETPLACE", "3000.00", THU, card=True)  # a card, not a remittance
    accounts.received("INWARD REMITTANCE", "75000.00", THU)
    accounts.sent("ATM WDL DUBAI MALL", "400.00", THU)  # cash, no exchange house named
    accounts.received("INWARD REMITTANCE", "10000.00", THU)
    accounts.sent("POS 3301 SHARAF DG DUBAI", "600.00", THU)  # a purchase, not a remittance
    accounts.received("INWARD REMITTANCE", "15000.00", THU)
    assert pairs(asha.id) == first


def test_a_card_payment_at_an_exchange_house(rates: None, asha: User, accounts: Accounts) -> None:
    sent = accounts.sent("AL ANSARI EXCHANGE DUBAI AE", "5000.00", THU, card=True)
    got = accounts.received("NEFT CR AL ANSARI EXCHANGE", "122500.00", day(4))
    assert pairs(asha.id) == {(sent, got, "exchange_house")}
    assert costs(asha.id) == {(sent, got): Decimal("100.00")}
    assert state(asha.id, sent) == MOVED
    assert state(asha.id, got) == MOVED


def test_cash_taken_to_an_exchange_house_leaves_the_cash_pool(
    rates: None, asha: User, accounts: Accounts
) -> None:
    cash = accounts.sent("ATM WDL DUBAI MALL", "2000.00", THU)
    assert state(asha.id, cash)[0] == "cash_withdrawal"
    got = accounts.received("INWARD REMITTANCE LULU EXCHANGE", "49000.00", day(1))
    assert pairs(asha.id) == {(cash, got, "exchange_house")}
    assert costs(asha.id) == {(cash, got): Decimal("40.00")}
    assert state(asha.id, cash) == MOVED  # no longer a cash withdrawal: not in the pool

    # Its counterpart gone, it is a cash withdrawal again, counted as spend.
    with user_session(asha.id) as db:
        document = db.scalars(
            select(Statement.document_id).where(Statement.account_id == accounts.hdfc)
        ).one()
        db.delete(db.get_one(Document, document))
        db.flush()
        refresh_pairs(db, asha.id)
        db.commit()
    assert pairs(asha.id) == set()
    assert state(asha.id, cash)[0::3] == ("cash_withdrawal", "spend")


def test_a_same_currency_pair_wins_over_one_across_currencies(
    rates: None, asha: User, accounts: Accounts
) -> None:
    savings = accounts.book.account("savings", "7788", bank="ADCB")
    sent = accounts.sent("OWN ACCOUNT TRANSFER", "5000.00", THU)
    (same,) = accounts.book.statement(savings, [("OWN ACCOUNT TRANSFER", "5000.00", CREDIT, THU)])
    accounts.received("INWARD REMITTANCE ASHA MENON", "125000.00", THU)
    assert pairs(asha.id) == {(sent, same, "own_transfer")}


def test_the_closest_amount_wins_and_each_row_pairs_once(
    rates: None, asha: User, accounts: Accounts
) -> None:
    sent = accounts.sent("IB TRF", "5000.00", THU)
    far = accounts.received("INWARD REMITTANCE", "121000.00", THU)
    near = accounts.received("INWARD REMITTANCE", "124000.00", THU)
    assert pairs(asha.id) == {(sent, near, "cross_currency")}
    assert state(asha.id, far)[3] != "excluded"


def test_running_again_keeps_the_pair_and_a_new_rate_updates_its_cost(
    monkeypatch: pytest.MonkeyPatch, rates: None, asha: User, accounts: Accounts
) -> None:
    monkeypatch.setattr(tasks, "queue_merchants", lambda _user, _statement: None)
    sent = accounts.sent("IB TRF", "5000.00", THU)
    got = accounts.received("INWARD REMITTANCE", "122500.00", THU)
    with user_session(asha.id) as db:
        before = db.scalars(select(TransferPair.id)).all()
        result = refresh_pairs(db, asha.id)
        assert (result.pairs, result.added, result.removed) == (1, 0, 0)
        db.commit()

    set_rate(Decimal("0.0398"), THU)  # INR 122,500 is now AED 4,875.50
    with user_session(asha.id) as db:
        result = refresh_pairs(db, asha.id)
        assert (result.pairs, result.added, result.removed) == (1, 0, 0)
        db.commit()
        assert db.scalars(select(TransferPair.id)).all() == before
    assert costs(asha.id) == {(sent, got): Decimal("124.50")}


# --- The statement view ---


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


def test_the_statement_shows_the_pair_and_its_cost(
    rates: None, asha: User, accounts: Accounts, asha_client: TestClient
) -> None:
    sent = accounts.sent("IB TRF TO HDFC XXXX5566", "5000.00", THU)
    accounts.received("INWARD REMITTANCE", "122500.00", THU)
    with user_session(asha.id) as db:
        statement_id = db.get_one(Transaction, sent).statement_id
    response = asha_client.get(f"/statements/{statement_id}")
    assert response.status_code == 200
    (row,) = response.json()["transactions"]
    assert (row["transfer_kind"], row["transfer_cost_aed"], row["counted"]) == (
        "cross_currency",
        "100.00",
        False,
    )

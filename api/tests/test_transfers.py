"""Own transfers and card bill payments (S-27.1, architecture §10.2).

First the signals alone: an account's last digits and the user's name in a description. Then
pairing saved rows: a card bill payment, a transfer between bank accounts, two candidate
counterparts, a one-to-one choice between two of each, what never pairs (no signal, too far
apart, another currency, the same account, income), running it again, and a row whose pair is
gone. Then end to end: a card statement and a bank statement uploaded one after the other pair
up (the acceptance criteria: ENBD current → ENBD card payment AED 2,000 is excluded on both
sides), and deleting one statement types the other side again.

No test calls an AI service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.models import Account, Document, Statement, Transaction, TransferPair, User
from app.registry.admin import system_session
from app.registry.seed import seed_types
from app.statements import tasks
from app.statements.__main__ import main as statements_cli
from app.statements.classify import classify_rows
from app.statements.merchants import name_rows
from app.statements.transfers import names_of, names_user, refresh_pairs, shows_digits
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.pipeline_helpers import fake_txn_type
from tests.test_categories import load_migration
from tests.test_classify import upload_bank_statement
from tests.test_statement_checks import open_statement
from tests.test_statement_overlap import page, rows_of, upload_statement

BANK, CARD = "bank_account", "credit_card"
DEBIT, CREDIT = "debit", "credit"
NOV = dt.date(2026, 11, 1)


@pytest.fixture
def tree(db: Session) -> None:
    with system_session() as system:
        load_migration().seed(system.connection())
        system.commit()


@pytest.fixture
def asha(db: Session, tree: None) -> User:
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def ben(db: Session, tree: None) -> User:
    return make_user(db, email="ben@example.com", name="Ben Thomas")


# --- The signals ---


@pytest.mark.parametrize(
    ("description", "last4", "expected"),
    [
        ("CC PAYMENT ENBD CARD XXXX4821", "4821", True),
        ("TRANSFER TO A/C **4821", "4821", True),
        ("IB TRF TO 1012004821", "4821", True),
        ("PAYMENT TO CARD 4821", "4821", True),
        ("CARD4821 PAYMENT", "4821", True),
        ("CC PAYMENT ENBD CARD XXXX4821", "1234", False),
        ("REF 48219 PAYMENT", "4821", False),  # digits inside a longer run
        ("CC PAYMENT", "4821", False),
        (None, "4821", False),
        ("CC PAYMENT XXXX4821", None, False),
    ],
)
def test_last_digits(description: str | None, last4: str | None, expected: bool) -> None:
    assert shows_digits(description, last4) is expected


def test_the_users_name() -> None:
    names = names_of(["Asha Menon", "ASHA  MENON", "Asha", None, "MS ASHA R MENON"])
    assert names == [frozenset({"asha", "menon"}), frozenset({"ms", "asha", "menon"})]
    assert names_user("NEFT CR-HDFC0001234-ASHA MENON-OWN", names)
    assert names_user("IMPS/MENON ASHA/HDFC", names)
    assert not names_user("NEFT CR ASHA TRADING", names)  # one word is not enough
    assert not names_user("NEFT CR JOHN DOE", names)
    assert not names_user("ANYTHING", names_of(["Asha"]))  # a one-word name never matches


# --- Pairing saved rows ---


Row = tuple[str, Decimal | str, str, dt.date]  # description, amount, direction, date


class Book:
    """A user's accounts and statements, written straight to the database."""

    def __init__(self, user_id: uuid.UUID) -> None:
        self.user_id = user_id

    def account(
        self, type_: str, last4: str, currency: str = "AED", bank: str = "Emirates NBD"
    ) -> uuid.UUID:
        with user_session(self.user_id) as db:
            account = Account(
                user_id=self.user_id,
                bank=bank,
                country="AE" if currency == "AED" else "IN",
                type=type_,
                last4=last4,
                currency=currency,
            )
            db.add(account)
            db.commit()
            return account.id

    def statement(
        self, account_id: uuid.UUID, rows: list[Row], currency: str = "AED", *, pair: bool = True
    ) -> list[uuid.UUID]:
        """Save a statement of the account with `rows`, name and type them (rules only), which
        pairs them unless `pair` is false (rows saved before pairing existed). Returns the rows'
        ids in order."""
        with user_session(self.user_id) as db:
            account = db.get_one(Account, account_id)
            account_type = CARD if account.type == "credit_card" else BANK
            document = Document(
                user_id=self.user_id,
                source_channel="upload",
                original_filename="s.pdf",
                mime="application/pdf",
                size_bytes=1,
                sha256=uuid.uuid4().hex * 2,
                status="processed",
                doc_kind="card_statement" if account_type == CARD else "bank_statement",
                account_id=account_id,
            )
            db.add(document)
            db.flush()
            statement = Statement(
                user_id=self.user_id,
                document_id=document.id,
                account_id=account_id,
                account_type=account_type,
                currency=currency,
                page_count=1,
            )
            db.add(statement)
            db.flush()
            saved = []
            for n, (description, amount, direction, date) in enumerate(rows, start=1):
                row = Transaction(
                    user_id=self.user_id,
                    statement_id=statement.id,
                    account_id=account_id,
                    row_no=n,
                    page_no=1,
                    amount_page_no=1,
                    txn_date=date,
                    description_raw=description,
                    amount=Decimal(amount),
                    direction=direction,
                    currency=currency,
                )
                db.add(row)
                saved.append(row)
            db.flush()
            name_rows(db, self.user_id, saved, use_ai=False)
            classify_rows(db, self.user_id, saved, use_ai=False, pair=pair)
            db.commit()
            return [row.id for row in saved]


def pairs(user_id: uuid.UUID) -> set[tuple[uuid.UUID, uuid.UUID, str]]:
    with user_session(user_id) as db:
        return {
            (p.debit_txn_id, p.credit_txn_id, p.kind)
            for p in db.scalars(select(TransferPair).where(TransferPair.user_id == user_id))
        }


def state(user_id: uuid.UUID, txn_id: uuid.UUID) -> tuple[Any, ...]:
    """(type, type source, category, spend status, excluded reason) of one row."""
    with user_session(user_id) as db:
        row = db.get_one(Transaction, txn_id)
        return (
            row.txn_type,
            row.txn_type_source,
            row.category_id,
            row.spend_status,
            row.excluded_reason,
        )


CARD_PAID = ("card_payment", "pair", None, "excluded", "card_payment")
MOVED = ("own_transfer", "pair", None, "excluded", "own_transfer")


def test_a_card_bill_payment_is_excluded_on_both_sides(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    card = book.account("credit_card", "4821")
    (paid,) = book.statement(
        current, [("CC PAYMENT ENBD CARD XXXX4821", "2000.00", DEBIT, NOV.replace(day=5))]
    )
    (received,) = book.statement(
        card, [("PAYMENT RECEIVED - THANK YOU", "2000.00", CREDIT, NOV.replace(day=6))]
    )
    assert pairs(asha.id) == {(paid, received, "card_payment")}
    assert state(asha.id, paid) == CARD_PAID
    assert state(asha.id, received) == CARD_PAID


def test_a_transfer_between_bank_accounts_found_by_digits_and_name(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    savings = book.account("savings", "7788", bank="ADCB")
    # Neither description is worded as an own transfer: the rules leave both untyped.
    (sent,) = book.statement(
        current,
        [
            ("IB TRF TO 10120017788", "5000.00", DEBIT, NOV.replace(day=10)),
        ],
    )
    (got,) = book.statement(
        savings, [("INWARD TRF ASHA MENON", "5000.00", CREDIT, NOV.replace(day=11))]
    )
    assert pairs(asha.id) == {(sent, got, "own_transfer")}
    assert state(asha.id, sent) == MOVED
    assert state(asha.id, got) == MOVED


def test_of_two_candidate_counterparts_the_one_with_the_digits_wins(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    first_card = book.account("credit_card", "9900")
    second_card = book.account("credit_card", "4821")
    day = NOV.replace(day=5)
    (other,) = book.statement(first_card, [("PAYMENT RECEIVED", "2000.00", CREDIT, day)])
    (paid,) = book.statement(current, [("CC PAYMENT XXXX4821", "2000.00", DEBIT, day)])
    (received,) = book.statement(second_card, [("PAYMENT RECEIVED", "2000.00", CREDIT, day)])
    assert pairs(asha.id) == {(paid, received, "card_payment")}
    # The other card's payment stays a card payment by its own wording, in no pair.
    assert state(asha.id, other) == ("card_payment", "rule", None, "excluded", "card_payment")


def test_two_of_each_pair_one_to_one_by_the_closest_dates(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    savings = book.account("savings", "7788")
    sent = book.statement(
        current,
        [
            ("OWN ACCOUNT TRANSFER", "1000.00", DEBIT, NOV.replace(day=5)),
            ("OWN ACCOUNT TRANSFER", "1000.00", DEBIT, NOV.replace(day=6)),
        ],
    )
    got = book.statement(
        savings,
        [
            ("OWN ACCOUNT TRANSFER", "1000.00", CREDIT, NOV.replace(day=6)),
            ("OWN ACCOUNT TRANSFER", "1000.00", CREDIT, NOV.replace(day=7)),
        ],
    )
    # The 6th's closest credit is the 6th, but taking it would leave the 5th and the 7th alone:
    # the earlier debit takes its closest free credit first.
    assert pairs(asha.id) == {
        (sent[0], got[0], "own_transfer"),
        (sent[1], got[1], "own_transfer"),
    }


def test_never_paired(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    savings = book.account("savings", "7788")
    inr = book.account("savings", "5566", currency="INR", bank="HDFC Bank")
    day = NOV.replace(day=5)
    sent = book.statement(
        current,
        [
            ("IMPS JOHN DOE", "300.00", DEBIT, day),  # no signal on either side
            ("OWN ACCOUNT TRANSFER", "400.00", DEBIT, day),  # the credit is 3 days later
            ("OWN ACCOUNT TRANSFER", "500.00", DEBIT, day),  # the credit is in INR
            ("OWN ACCOUNT TRANSFER", "600.00", DEBIT, day),  # the credit is salary
            ("OWN ACCOUNT TRANSFER", "700.00", DEBIT, day),  # the credit is in the same account
            ("OWN ACCOUNT TRANSFER", "700.00", CREDIT, day),
        ],
    )
    book.statement(
        savings,
        [
            ("NEFT CR RAHUL KUMAR", "300.00", CREDIT, day),
            ("OWN ACCOUNT TRANSFER", "400.00", CREDIT, day + dt.timedelta(days=3)),
            ("SALARY ACME OWN ACCOUNT", "600.00", CREDIT, day),
        ],
    )
    book.statement(inr, [("OWN ACCOUNT TRANSFER", "500.00", CREDIT, day)], currency="INR")
    assert pairs(asha.id) == set()
    # Worded as own transfers, they are left out as probable own transfers (S-27.3).
    assert state(asha.id, sent[0])[3] is None  # untyped: the AI decides later
    assert state(asha.id, sent[1]) == (
        "own_transfer",
        "rule",
        None,
        "excluded",
        "probable_own_transfer",
    )


def test_running_again_keeps_the_same_pairs(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    card = book.account("credit_card", "4821")
    (paid,) = book.statement(current, [("CC PAYMENT XXXX4821", "2000.00", DEBIT, NOV)])
    (received,) = book.statement(card, [("PAYMENT RECEIVED", "2000.00", CREDIT, NOV)])
    with user_session(asha.id) as db:
        before = db.scalars(select(TransferPair.id)).all()
        for _ in range(2):
            result = refresh_pairs(db, asha.id)
            assert (result.pairs, result.added, result.removed) == (1, 0, 0)
        db.commit()
        assert db.scalars(select(TransferPair.id)).all() == before
    assert state(asha.id, paid) == CARD_PAID
    assert state(asha.id, received) == CARD_PAID


def test_a_row_whose_pair_is_gone_is_typed_again(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    queued: list[uuid.UUID] = []
    monkeypatch.setattr(tasks, "queue_merchants", lambda _user, statement: queued.append(statement))
    book = Book(asha.id)
    current = book.account("current", "3301")
    card = book.account("credit_card", "4821")
    (paid,) = book.statement(current, [("IB TRF XXXX4821", "2000.00", DEBIT, NOV)])
    (received,) = book.statement(card, [("PAYMENT RECEIVED", "2000.00", CREDIT, NOV)])
    assert pairs(asha.id) == {(paid, received, "card_payment")}
    with user_session(asha.id) as db:
        statement_id = db.get_one(Transaction, paid).statement_id
        card_document = db.scalars(
            select(Statement.document_id).where(Statement.account_id == card)
        ).one()
        db.delete(db.get_one(Document, card_document))
        db.flush()
        refresh_pairs(db, asha.id)
        assert queued == []  # only once the work is committed
        db.commit()
    assert pairs(asha.id) == set()
    # The rules don't know "IB TRF": untyped, and the AI is asked in the background.
    assert state(asha.id, paid) == (None, None, None, None, None)
    assert queued == [statement_id]


def test_make_classify_transactions_pairs_rows_saved_before(
    asha: User, capsys: pytest.CaptureFixture[str]
) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    card = book.account("credit_card", "4821")
    (paid,) = book.statement(current, [("CC PAYMENT XXXX4821", "2000.00", DEBIT, NOV)], pair=False)
    (received,) = book.statement(card, [("PAYMENT RECEIVED", "2000.00", CREDIT, NOV)], pair=False)
    assert pairs(asha.id) == set()
    assert statements_cli(["classify", "--no-ai"]) == 0
    assert "1 transfer pair(s)" in capsys.readouterr().out
    assert pairs(asha.id) == {(paid, received, "card_payment")}
    assert state(asha.id, paid) == CARD_PAID


def test_transfer_pairs_are_isolated(asha: User) -> None:
    def make_pair(db: Session, user_id: uuid.UUID) -> uuid.UUID:
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename="s.pdf",
            mime="application/pdf",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status="processed",
            doc_kind="bank_statement",
        )
        db.add(document)
        db.flush()
        statement = Statement(
            user_id=user_id, document_id=document.id, account_type=BANK, page_count=1
        )
        db.add(statement)
        db.flush()
        sides = [
            Transaction(
                user_id=user_id,
                statement_id=statement.id,
                row_no=n,
                page_no=1,
                amount_page_no=1,
                amount=Decimal("1.00"),
                direction=direction,
                currency="AED",
            )
            for n, direction in ((1, DEBIT), (2, CREDIT))
        ]
        db.add_all(sides)
        db.flush()
        pair = TransferPair(
            user_id=user_id,
            debit_txn_id=sides[0].id,
            credit_txn_id=sides[1].id,
            kind="own_transfer",
        )
        db.add(pair)
        db.flush()
        return pair.id

    assert_isolated("transfer_pairs", make_pair)


def test_a_user_never_pairs_with_another_users_rows(asha: User, ben: User) -> None:
    asha_book, ben_book = Book(asha.id), Book(ben.id)
    current = asha_book.account("current", "3301")
    bens_card = ben_book.account("credit_card", "4821")
    ben_book.statement(bens_card, [("PAYMENT RECEIVED", "2000.00", CREDIT, NOV)])
    asha_book.statement(current, [("CC PAYMENT XXXX4821", "2000.00", DEBIT, NOV)])
    assert pairs(asha.id) == set()
    assert pairs(ben.id) == set()


# --- End to end ---


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


@pytest.fixture
def seeded(db: Session) -> Session:
    seed_types(db, get_settings().schemas_path)
    db.commit()
    return db


def shown(statement: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [
        (t["txn_type"], t["spend_status"], t["excluded_reason"], t["counted"])
        for t in statement["transactions"]
    ]


def test_enbd_current_to_enbd_card_payment_is_excluded_on_both_sides(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    router = fake_txn_type(monkeypatch)
    card_rows = [
        {"date": "2026-11-02", "description": "POS 4821 CARREFOUR MOE DUBAI AE", "debit": "250.00"},
        {"date": "2026-11-06", "description": "PAYMENT RECEIVED - THANK YOU", "credit": "2000.00"},
    ]
    card_document = upload_statement(
        asha_client, monkeypatch, "nov", page("2026-11-01", "2026-11-30", card_rows)
    )
    bank_rows = [
        {"date": "2026-11-01", "description": "SALARY ACME TECHNOLOGIES LLC", "credit": "25000.00"},
        {"date": "2026-11-05", "description": "IB TRF ENBD CARD XXXX4821", "debit": "2000.00"},
    ]
    bank_document = upload_bank_statement(asha_client, monkeypatch, bank_rows)

    card = open_statement(asha_client, card_document)
    bank = open_statement(asha_client, bank_document)
    assert shown(card) == [
        ("purchase", "spend", None, True),
        ("card_payment", "excluded", "card_payment", False),
    ]
    assert shown(bank) == [
        ("salary", "income", None, True),
        ("card_payment", "excluded", "card_payment", False),
    ]
    paid, received = rows_of(asha.id, bank_document)[1], rows_of(asha.id, card_document)[1]
    assert pairs(asha.id) == {(paid.id, received.id, "card_payment")}
    assert router.requests == []

    # Deleting the card statement: the bank's side is no longer paired, so it's typed again.
    router = fake_txn_type(
        monkeypatch, {"items": [{"item": 1, "type": "sent_to_others", "category": None}]}
    )
    assert asha_client.delete(f"/documents/{card_document}").status_code == 204
    assert pairs(asha.id) == set()
    assert len(router.requests) == 1  # in the background (inline in tests)
    assert shown(open_statement(asha_client, bank_document))[1] == (
        "sent_to_others",
        "spend",
        None,
        True,
    )

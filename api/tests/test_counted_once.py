"""Transfers, instalments and refunds counted once (S-36.5, REVIEW.md M4, M5, M7 and #8).

- **M4.** A debit-card purchase at Lulu and a card's "payment received" of the same amount the
  next day used to pair as a card bill payment on the credit's wording alone, so the purchase
  left spend. A debit already typed as a purchase now needs a signal of its own; otherwise it
  stays a purchase and the user is asked whether it paid the card.
- **M5.** "Always treat this merchant as a purchase" used to retype an instalment linked to its
  purchase too, so every instalment added to spend.
- **M7.** A row the AI couldn't type (the call failed after its retries) stayed out of spend for
  good: an hourly job now asks again, and the Overview shows how many are waiting.
- **#8.** A reversed charge that gets linked to its invoice in a run becomes counted again, and
  its credit a refund: a refund document for it must take the money off once, in that same run.

No test calls an AI service.
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.db import user_session
from app.llm.base import LLMProviderError
from app.models import CardPaymentQuestion, Document, Statement, Transaction, User
from app.statements.classify import classify_statement
from app.statements.special import refresh_accounts
from app.statements.tasks import type_untyped_task
from app.statements.transfers import refresh_pairs
from app.worker import celery_app
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.pipeline_helpers import fake_txn_type
from tests.test_classify import statement_with
from tests.test_matching import AUTO, CARD, CREDIT, DEBIT, NOV, bill, links, tree  # noqa: F401 - fixture
from tests.test_spend_ledger import Books
from tests.test_transfers import Book, pairs, state

D = Decimal
LULU = "LULU HYPERMARKET DUBAI AE"
PAYMENT_RECEIVED = "PAYMENT RECEIVED - THANK YOU"
NOON = "NOON.COM DUBAI AE"


@pytest.fixture
def asha(db: Session, tree: None) -> User:  # noqa: F811
    return make_user(db, email="asha@example.com", name="Asha Menon")


def spend_total(user_id: uuid.UUID) -> Decimal:
    with user_session(user_id) as db:
        total = db.scalar(text("SELECT coalesce(sum(aed), 0) FROM spend_ledger"))
    return D(total).quantize(D("0.01"))


def saved(
    book: Book, account: uuid.UUID, rows: list[tuple[str, str, str, dt.date]]
) -> list[uuid.UUID]:
    """A statement saved as the pipeline leaves it: AED amounts, then every account rule worked
    out again (which ends by pairing and matching)."""
    ids = book.statement(account, [(d, D(a), w, day) for d, a, w, day in rows])
    with user_session(book.user_id) as db:
        db.execute(
            update(Transaction).where(Transaction.id.in_(ids)).values(amount_aed=Transaction.amount)
        )
        refresh_accounts(db, book.user_id, [account])
        db.commit()
    return ids


# --- M4: a purchase is never hidden as a card payment ---


def overview_alerts(user: User) -> dict[str, Any]:
    with signed_in(user.email) as client:
        response = client.get("/overview", params={"date_from": "2026-01-01"})
    assert response.status_code == 200, response.text
    alerts: dict[str, Any] = response.json()["alerts"]
    return alerts


def waiting(user: User, what: str) -> list[str]:
    with signed_in(user.email) as client:
        response = client.get("/transactions", params={"waiting": what})
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


def lulu_and_card_payment(user: User) -> tuple[uuid.UUID, uuid.UUID]:
    """AED 500 at Lulu from the current account, and a card's AED 500 payment received the next
    day: (the purchase, the payment)."""
    book = Book(user.id)
    current = book.account("current", "1122")
    card = book.account("credit_card", "4821")
    [purchase] = saved(book, current, [(LULU, "500.00", DEBIT, NOV)])
    [payment] = saved(
        book, card, [(PAYMENT_RECEIVED, "500.00", CREDIT, NOV + dt.timedelta(days=1))]
    )
    return purchase, payment


def answer(user: User, txn_id: uuid.UUID, paid: bool) -> dict[str, Any]:
    with signed_in(user.email) as client:
        response = client.post(f"/transactions/{txn_id}/card-payment", json={"paid": paid})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_a_purchase_and_a_card_payment_received_the_next_day_stay_apart(asha: User) -> None:
    purchase, payment = lulu_and_card_payment(asha)

    assert pairs(asha.id) == set()
    assert state(asha.id, purchase)[0] == "purchase"
    assert state(asha.id, payment)[0] == "card_payment"
    assert spend_total(asha.id) == D("500.00")


def test_the_purchase_is_asked_about(asha: User) -> None:
    purchase, payment = lulu_and_card_payment(asha)

    assert overview_alerts(asha)["possible_card_payments"] == 1
    assert waiting(asha, "card_payment") == [str(purchase)]
    with signed_in(asha.email) as client:
        detail = client.get(f"/transactions/{purchase}").json()
        other_side = client.get(f"/transactions/{payment}").json()
    question = detail["card_payment_question"]
    assert (question["kind"], question["debit"]) == ("card_payment", True)
    assert (question["other"]["id"], question["other"]["amount"]) == (str(payment), "500.00")
    assert other_side["card_payment_question"]["debit"] is False

    # Worked out again, it is the same one question.
    with user_session(asha.id) as db:
        refresh_pairs(db, asha.id)
        db.commit()
        assert len(db.scalars(select(CardPaymentQuestion)).all()) == 1


def test_yes_pairs_them_and_both_leave_spend(asha: User) -> None:
    purchase, payment = lulu_and_card_payment(asha)

    detail = answer(asha, purchase, paid=True)

    assert detail["pair"]["kind"] == "card_payment"
    assert detail["card_payment_question"] is None
    assert pairs(asha.id) == {(purchase, payment, "card_payment")}
    assert spend_total(asha.id) == D("0.00")
    assert overview_alerts(asha)["possible_card_payments"] == 0
    with user_session(asha.id) as db:  # the answer is kept when the pairs are worked out again
        refresh_pairs(db, asha.id)
        db.commit()
    assert pairs(asha.id) == {(purchase, payment, "card_payment")}


def test_no_keeps_the_purchase_and_never_asks_again(asha: User) -> None:
    purchase, _payment = lulu_and_card_payment(asha)

    detail = answer(asha, purchase, paid=False)

    assert (detail["txn_type"], detail["card_payment_question"]) == ("purchase", None)
    with user_session(asha.id) as db:
        refresh_pairs(db, asha.id)
        db.commit()
    assert pairs(asha.id) == set()
    assert spend_total(asha.id) == D("500.00")
    assert overview_alerts(asha)["possible_card_payments"] == 0
    with signed_in(asha.email) as client:
        again = client.post(f"/transactions/{purchase}/card-payment", json={"paid": True})
    assert again.status_code == 400


def test_card_payment_questions_are_isolated(asha: User) -> None:
    def make_question(db: Session, user_id: uuid.UUID) -> uuid.UUID:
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
            user_id=user_id, document_id=document.id, account_type="bank_account", page_count=1
        )
        db.add(statement)
        db.flush()
        rows = [
            Transaction(
                user_id=user_id,
                statement_id=statement.id,
                row_no=n,
                page_no=1,
                amount_page_no=1,
                amount=D("1.00"),
                direction=direction,
                currency="AED",
            )
            for n, direction in enumerate((DEBIT, CREDIT), start=1)
        ]
        db.add_all(rows)
        db.flush()
        question = CardPaymentQuestion(
            user_id=user_id,
            debit_txn_id=rows[0].id,
            credit_txn_id=rows[1].id,
            kind="card_payment",
            status="open",
        )
        db.add(question)
        db.flush()
        return question.id

    assert_isolated("card_payment_questions", make_question)


def test_a_debit_that_names_the_card_still_pays_it(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "1122")
    card = book.account("credit_card", "4821")
    [debit] = saved(book, current, [("CC PAYMENT ENBD CARD XXXX4821", "500.00", DEBIT, NOV)])
    [credit] = saved(book, card, [(PAYMENT_RECEIVED, "500.00", CREDIT, NOV + dt.timedelta(days=1))])

    assert pairs(asha.id) == {(debit, credit, "card_payment")}
    assert spend_total(asha.id) == D("0.00")


# --- M5: merchant rules leave instalments alone ---


def test_a_purchase_rule_leaves_the_linked_instalment_alone(asha: User) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    purchase = books.row(card, "3600.00", merchant="Sharaf DG", category_name="Electronics")
    instalment = books.row(
        card, "300.00", "instalment", merchant="Sharaf DG", instalment_of_id=purchase
    )
    assert spend_total(asha.id) == D("3600.00")

    with signed_in(asha.email) as client:
        client_rule(client, purchase, "purchase")

    with user_session(asha.id) as db:
        row = db.get_one(Transaction, instalment)
        assert (row.txn_type, row.instalment_of_id) == ("instalment", purchase)
    assert spend_total(asha.id) == D("3600.00")


def client_rule(client: TestClient, txn_id: uuid.UUID, txn_type: str) -> None:
    response = client.post(
        f"/transactions/{txn_id}/rule", json={"target": "merchant", "txn_type": txn_type}
    )
    assert response.status_code == 200, response.text


# --- #8: a reversed charge linked in the same run takes the refund off once ---


def test_a_reversed_charge_linked_to_its_invoice_takes_the_refund_off_once(asha: User) -> None:
    book = Book(asha.id)
    card = book.account("credit_card", "4821")
    refund = bill(asha.id, "Noon", "-500.00", NOV + dt.timedelta(days=3), doc_kind="refund")
    charge, credit = saved(
        book,
        card,
        [(NOON, "500.00", DEBIT, NOV), (NOON, "500.00", CREDIT, NOV + dt.timedelta(days=4))],
    )
    # No invoice yet: the credit reverses the charge and neither counts; the credit note waits.
    with user_session(asha.id) as db:
        assert db.get_one(Transaction, credit).reversal_of_id == charge

    order = bill(asha.id, "Noon", "500.00")

    # In that one run the charge pays the order, the credit becomes a refund and the credit note
    # is linked to it: 500 - 500, not 500 - 500 - 500.
    assert links(asha.id) == {(order, charge): AUTO, (refund, credit): AUTO}
    assert spend_total(asha.id) == D("0.00")


# --- M7: rows a failed AI call left untyped are typed by a job ---


def test_an_untyped_row_is_typed_by_the_hourly_job(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    fake_txn_type(monkeypatch, LLMProviderError("down"))
    statement_id = statement_with(asha.id, [("ZQX 88213 TRADING", DEBIT)])
    with user_session(asha.id) as db:
        statement = db.get_one(Statement, statement_id)
        classify_statement(db, statement)
        db.commit()
        [row] = db.scalars(select(Transaction).where(Transaction.statement_id == statement_id))
        row_id = row.id
    assert state(asha.id, row_id)[0] is None
    assert overview_alerts(asha)["untyped"] == 1
    assert waiting(asha, "type") == [str(row_id)]

    router = fake_txn_type(
        monkeypatch, {"items": [{"item": 1, "type": "purchase", "category": None}]}
    )
    assert type_untyped_task() == 1  # eager in tests: the llm task runs inline

    assert state(asha.id, row_id)[0] == "purchase"
    assert len(router.requests) == 1
    assert overview_alerts(asha)["untyped"] == 0
    assert type_untyped_task() == 0  # nothing left: no AI call


def test_the_job_runs_hourly_on_the_maintenance_queue() -> None:
    entry = celery_app.conf.beat_schedule["type-untyped-rows"]
    assert entry["task"] == "statements.type_untyped"
    assert entry["options"] == {"queue": "maintenance"}
    assert sorted(entry["schedule"].minute) == [27]

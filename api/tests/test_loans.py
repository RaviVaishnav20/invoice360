"""Loans from bank statements (S-34.19).

Statement rows are written straight to the database untyped, then classified by the rules
(`schemas/txn_type/v2/rules.json`, no AI), which also groups them into loans (`app.loans.detect`).
No test calls an AI service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.loans.detect import add_months, detect_loans, group_rows, kind_of, loan_number
from app.models import Loan, Transaction, User, UserRole
from app.statements.classify import classify_rows
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.test_spend_ledger import Books, lines, tree  # noqa: F401 - fixture

D = Decimal
DEBIT, CREDIT = "debit", "credit"
LOAN_NO = "LOAN A/C 009876543210"


@pytest.fixture
def asha(db: Session, tree: None) -> User:  # noqa: F811
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


class Bank(Books):
    """A user's bank accounts and their rows, as printed: untyped until `classify`."""

    def add(
        self,
        account_id: uuid.UUID,
        day: dt.date,
        amount: str,
        description: str,
        direction: str = DEBIT,
        aed: str | None = None,
    ) -> uuid.UUID:
        with user_session(self.user_id) as db:
            row = Transaction(
                user_id=self.user_id,
                statement_id=self.statements[account_id],
                account_id=account_id,
                row_no=self._next_row(account_id),
                page_no=1,
                amount_page_no=1,
                txn_date=day,
                description_raw=description,
                amount=D(amount),
                direction=direction,
                currency="AED" if aed is None else "INR",
                amount_aed=D(aed or amount),
                fx_rate=None if aed is None else D(aed) / D(amount),
            )
            db.add(row)
            db.commit()
            return row.id

    def classify(self) -> None:
        with user_session(self.user_id) as db:
            rows = db.scalars(select(Transaction).where(Transaction.user_id == self.user_id)).all()
            classify_rows(db, self.user_id, rows, use_ai=False)
            db.commit()


def loans(user_id: uuid.UUID) -> list[Loan]:
    with user_session(user_id) as db:
        found = list(db.scalars(select(Loan).order_by(Loan.start_date)))
        db.expunge_all()
        return found


def txn(user_id: uuid.UUID, txn_id: uuid.UUID) -> Transaction:
    with user_session(user_id) as db:
        row = db.get_one(Transaction, txn_id)
        db.expunge(row)
        return row


def personal_loan(bank: Bank, account: uuid.UUID) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """A disbursal of 50,000 in January and three EMIs of 2,300, each printing the loan number."""
    disbursal = bank.add(
        account, dt.date(2026, 1, 5), "50000.00", f"LOAN DISBURSAL {LOAN_NO}", CREDIT
    )
    emis = [
        bank.add(account, dt.date(2026, month, 5), "2300.00", f"PL EMI {LOAN_NO}")
        for month in (2, 3, 4)
    ]
    return disbursal, emis


# --- the pieces ---


def test_the_loan_number_keeps_only_its_last_4_digits() -> None:
    assert loan_number("PL EMI LOAN A/C 009876543210") == "3210"
    assert loan_number("LN NO: XXXX5678 EMI") == "5678"
    assert loan_number("LOAN EMI") is None
    assert loan_number("LOAN EMI 12 OF 36") is None  # too short to be a loan number


def test_the_kind_comes_from_the_words() -> None:
    assert kind_of(["CAR LOAN EMI"]).value == "car"
    assert kind_of(["HOUSING LOAN REPAYMENT"]).value == "home"
    assert kind_of(["PL EMI"]).value == "personal"
    assert kind_of(["LOAN RECOVERY"]).value == "other"


def test_months_are_added_to_the_end_of_a_short_month() -> None:
    assert add_months(dt.date(2026, 1, 31), 1) == dt.date(2026, 2, 28)
    assert add_months(dt.date(2026, 11, 15), 2) == dt.date(2027, 1, 15)


def test_group_rows_of_nothing_is_nothing() -> None:
    assert group_rows([]) == []


# --- finding a loan ---


def test_statement_rows_give_one_loan_with_its_disbursal_and_payments(asha: User) -> None:
    bank = Bank(asha.id)
    account = bank.account()
    disbursal, emis = personal_loan(bank, account)
    bank.classify()

    [loan] = loans(asha.id)
    assert (loan.lender, loan.loan_last4, loan.kind, loan.currency) == (
        "Emirates NBD",
        "3210",
        "personal",
        "AED",
    )
    assert (loan.amount, loan.monthly_payment, loan.start_date) == (
        D("50000.00"),
        D("2300.00"),
        dt.date(2026, 1, 5),
    )
    assert loan.status == "active"
    got = txn(asha.id, disbursal)
    assert (got.txn_type, got.txn_type_source, got.loan_id) == ("loan_disbursal", "rule", loan.id)
    for emi in emis:
        row = txn(asha.id, emi)
        assert (row.txn_type, row.loan_id) == ("loan_payment", loan.id)


def test_payments_are_not_spend_and_the_disbursal_is_not_income(asha: User) -> None:
    bank = Bank(asha.id)
    account = bank.account()
    disbursal, emis = personal_loan(bank, account)
    bank.add(account, dt.date(2026, 2, 9), "120.00", "CASH WITHDRAWAL MALL OF THE EMIRATES")
    bank.classify()

    for row_id in (disbursal, *emis):
        row = txn(asha.id, row_id)
        assert (row.spend_status, row.excluded_reason) == ("excluded", "loan")
        assert row.category_id is None
    # Only the cash withdrawal reaches the spend ledger (and so the Overview).
    assert [aed for _, aed, _ in lines(asha.id)] == [D("120.00")]


def test_running_detection_twice_adds_nothing(asha: User) -> None:
    bank = Bank(asha.id)
    personal_loan(bank, bank.account())
    bank.classify()
    before = [(x.id, x.match_keys, x.status) for x in loans(asha.id)]
    bank.classify()
    with user_session(asha.id) as db:
        result = detect_loans(db, asha.id)
        db.commit()
    assert result.created == 0 and result.deleted == 0
    assert [(x.id, x.match_keys, x.status) for x in loans(asha.id)] == before


def test_emis_without_a_number_are_grouped_by_lender_and_amount(asha: User) -> None:
    bank = Bank(asha.id)
    account = bank.account()
    for month in (2, 3, 4):
        bank.add(account, dt.date(2026, month, 1), "1500.00", "CAR LOAN EMI")
        bank.add(account, dt.date(2026, month, 10), "800.00", "LOAN REPAYMENT")
    bank.classify()
    found = sorted((x.monthly_payment, x.kind) for x in loans(asha.id))
    assert found == [(D("800.00"), "other"), (D("1500.00"), "car")]


# --- closing ---


def test_a_loan_paid_off_is_closed_once_its_payments_stop(asha: User) -> None:
    bank = Bank(asha.id)
    account = bank.account()
    bank.add(account, dt.date(2026, 1, 10), "6000.00", "LOAN DISBURSED", CREDIT)
    for month in (2, 3, 4):
        bank.add(account, dt.date(2026, month, 10), "2100.00", "CAR LOAN EMI")
    bank.classify()
    # Paid 6,300 ≥ 6,000, but the statements end with the last payment: still running.
    [loan] = loans(asha.id)
    assert loan.status == "active"

    bank.add(account, dt.date(2026, 7, 20), "45.00", "POS CARREFOUR DUBAI AE")  # later months
    bank.classify()
    [loan] = loans(asha.id)
    assert (loan.status, loan.closed_reason, loan.closed_on) == (
        "closed",
        "paid_off",
        dt.date(2026, 4, 10),
    )


def test_a_settlement_payment_closes_the_loan(asha: User) -> None:
    bank = Bank(asha.id)
    account = bank.account()
    for month in (2, 3):
        bank.add(account, dt.date(2026, month, 3), "1000.00", "PERSONAL LOAN EMI")
    bank.add(account, dt.date(2026, 4, 3), "18250.00", "PERSONAL LOAN FORECLOSURE")
    bank.classify()
    [loan] = loans(asha.id)
    assert (loan.status, loan.closed_reason, loan.closed_on) == (
        "closed",
        "final_row",
        dt.date(2026, 4, 3),
    )


def test_payments_that_stop_short_ask_the_user(asha: User, client: TestClient) -> None:
    bank = Bank(asha.id)
    account = bank.account()
    personal_loan(bank, account)
    bank.add(account, dt.date(2026, 8, 1), "45.00", "POS CARREFOUR DUBAI AE")
    bank.classify()
    [shown] = client.get("/loans").json()
    assert (shown["status"], shown["needs_check"]) == ("active", True)
    assert D(shown["left"]) == D("43100.00")  # 50,000 less 3 EMIs of 2,300

    answered = client.patch(f"/loans/{shown['id']}", json={"still_active": True})
    assert answered.status_code == 200, answered.text
    assert answered.json()["needs_check"] is False
    # Asked again only when later statements still show no payment.
    bank.add(account, dt.date(2026, 9, 1), "45.00", "POS CARREFOUR DUBAI AE")
    bank.classify()
    assert client.get("/loans").json()[0]["needs_check"] is True


# --- the API ---


def test_the_loans_page_lists_active_then_closed_with_figures(
    asha: User, client: TestClient
) -> None:
    bank = Bank(asha.id)
    personal_loan(bank, bank.account())
    india = bank.account("savings", "INR", "HDFC Bank")
    bank.add(india, dt.date(2025, 3, 1), "100000.00", "LOAN DISBURSAL", CREDIT, aed="4400.00")
    bank.add(india, dt.date(2025, 4, 1), "52000.00", "HOME LOAN EMI", aed="2288.00")
    bank.add(india, dt.date(2025, 5, 1), "52000.00", "HOME LOAN EMI FINAL", aed="2288.00")
    bank.classify()

    shown = client.get("/loans").json()
    assert [(x["lender"], x["status"]) for x in shown] == [
        ("Emirates NBD", "active"),
        ("HDFC Bank", "closed"),
    ]
    active, closed = shown
    assert (D(active["paid"]), D(active["paid_aed"]), active["payments"]) == (
        D("6900.00"),
        D("6900.00"),
        3,
    )
    assert active["next_payment"] == "2026-05-05"
    assert [m["month"] for m in active["months"]] == ["2026-02", "2026-03", "2026-04"]
    assert (closed["currency"], closed["kind"], D(closed["paid_aed"])) == (
        "INR",
        "home",
        D("4576.00"),
    )
    assert D(closed["amount_aed"]) == D("4400.00")
    assert closed["left"] is None and closed["next_payment"] is None


def test_the_users_changes_are_kept_when_loans_are_found_again(
    asha: User, client: TestClient
) -> None:
    bank = Bank(asha.id)
    personal_loan(bank, bank.account())
    bank.classify()
    [shown] = client.get("/loans").json()
    edited = client.patch(
        f"/loans/{shown['id']}",
        json={
            "lender": "ENBD personal loan",
            "amount": "48000.00",
            "rate": "6.25",
            "kind": "other",
        },
    )
    assert edited.status_code == 200, edited.text
    bank.classify()
    [loan] = loans(asha.id)
    assert (loan.lender, loan.amount, loan.rate, loan.kind) == (
        "ENBD personal loan",
        D("48000.00"),
        D("6.25"),
        "other",
    )
    assert sorted(loan.edited) == ["amount", "kind", "lender", "rate"]

    closed = client.patch(f"/loans/{shown['id']}", json={"status": "closed"})
    assert (closed.json()["status"], closed.json()["closed_reason"]) == ("closed", "user")
    bank.classify()
    assert loans(asha.id)[0].status == "closed"


def test_a_bad_edit_is_refused(asha: User, client: TestClient) -> None:
    bank = Bank(asha.id)
    personal_loan(bank, bank.account())
    bank.classify()
    [shown] = client.get("/loans").json()
    for body in ({"amount": "-5"}, {"rate": "120"}, {"lender": "  "}, {"kind": "boat"}, {"x": 1}):
        assert client.patch(f"/loans/{shown['id']}", json=body).status_code == 422, body


def test_merging_two_loans_keeps_one_when_found_again(asha: User, client: TestClient) -> None:
    bank = Bank(asha.id)
    account = bank.account()
    for month in (2, 3):
        bank.add(account, dt.date(2026, month, 1), "1500.00", "LOAN EMI")
    for month in (4, 5):
        bank.add(account, dt.date(2026, month, 1), "1650.00", "LOAN EMI")  # the EMI went up
    bank.classify()
    first, second = client.get("/loans").json()
    merged = client.post(f"/loans/{first['id']}/merge", json={"into": second["id"]})
    assert merged.status_code == 200, merged.text
    assert merged.json()["payments"] == 4
    bank.classify()
    [loan] = loans(asha.id)
    assert str(loan.id) == second["id"]
    assert client.post(f"/loans/{loan.id}/merge", json={"into": str(loan.id)}).status_code == 422


def test_another_users_loan_is_a_404(asha: User, db: Session, client: TestClient) -> None:
    ben = make_user(db, email="ben@example.com", name="Ben Thomas")
    bank = Bank(ben.id)
    personal_loan(bank, bank.account())
    bank.classify()
    [theirs] = loans(ben.id)
    assert client.get("/loans").json() == []
    assert client.patch(f"/loans/{theirs.id}", json={"status": "closed"}).status_code == 404
    assert (
        client.post(f"/loans/{theirs.id}/merge", json={"into": str(theirs.id)}).status_code == 404
    )


# --- who can see loans (the admin role's grants: test_admin_statement_spend.CLOSED) ---


def make_loan(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    loan = Loan(
        user_id=user_id, lender="Emirates NBD", currency="AED", kind="personal", status="active"
    )
    db.add(loan)
    db.flush()
    return loan.id


def test_loans_are_isolated(clean_state: None) -> None:
    assert_isolated("loans", make_loan)


def test_the_admins_view_as_cant_read_loans(db: Session, asha: User) -> None:
    bank = Bank(asha.id)
    personal_loan(bank, bank.account())
    bank.classify()
    [loan] = loans(asha.id)
    admin = make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)
    with signed_in(admin.email) as admin_client:
        assert admin_client.get("/loans").json() == []  # the admin's own: none
        started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
        assert started.status_code == 200, started.text
        assert admin_client.get("/loans").status_code == 403
        assert admin_client.patch(f"/loans/{loan.id}", json={"status": "closed"}).status_code == 403

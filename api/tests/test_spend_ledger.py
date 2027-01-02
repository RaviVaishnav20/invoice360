"""The spend ledger: every row of architecture §10.1 (S-29.1).

Each scenario writes a user's invoices and statement rows straight to the database, gives each row
its spend status as `app.statements.spend` does, and reads the `spend_ledger` view: which lines it
holds, of what kind, for how much, under which category. A few go on to the Overview, Insights,
Recurring and Trips to show they count the same lines. Last, the view keeps each user's lines to
themselves. No test calls an AI service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.db import user_session
from app.ledger import SPEND_LEDGER
from app.models import (
    Account,
    Category,
    Document,
    Invoice,
    Payee,
    PaymentLink,
    Statement,
    Transaction,
    TransferPair,
    TransferPrompt,
    User,
)
from app.overview import service as overview_service
from app.registry.admin import system_session
from app.statements import spend
from app.statements.payees import pattern_of
from tests.helpers import make_user, signed_in
from tests.test_categories import load_migration
from tests.test_overview import add_invoice

D = Decimal
DEC = dt.date(2026, 12, 3)
TODAY = dt.date(2026, 12, 15)
DEBIT, CREDIT = "debit", "credit"


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview_service, "today", lambda *_: TODAY)


@pytest.fixture
def tree(db: Session) -> None:
    with system_session() as system:
        load_migration().seed(system.connection())
        system.commit()


@pytest.fixture
def asha(db: Session, tree: None) -> User:
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def category(name: str) -> uuid.UUID:
    with system_session() as system:
        found = system.scalar(select(Category.id).where(Category.name == name))
    assert found is not None, name
    return found


class Books:
    """A user's accounts and statement rows, typed as the rules would and given their status."""

    def __init__(self, user_id: uuid.UUID) -> None:
        self.user_id = user_id
        self.statements: dict[uuid.UUID, uuid.UUID] = {}
        self.rows: dict[uuid.UUID, int] = {}

    def account(
        self, type_: str = "current", currency: str = "AED", bank: str = "Emirates NBD"
    ) -> uuid.UUID:
        with user_session(self.user_id) as db:
            account = Account(
                user_id=self.user_id,
                bank=bank,
                country="AE" if currency == "AED" else "IN",
                type=type_,
                last4=str(1000 + len(self.statements))[-4:],
                currency=currency,
            )
            db.add(account)
            db.flush()
            document = Document(
                user_id=self.user_id,
                source_channel="upload",
                original_filename="s.pdf",
                mime="application/pdf",
                size_bytes=1,
                sha256=uuid.uuid4().hex * 2,
                status="processed",
                doc_kind="bank_statement",
                account_id=account.id,
            )
            db.add(document)
            db.flush()
            statement = Statement(
                user_id=self.user_id,
                document_id=document.id,
                account_id=account.id,
                account_type="bank_account",
                currency=currency,
                page_count=1,
            )
            db.add(statement)
            db.commit()
            self.statements[account.id] = statement.id
            return account.id

    def row(
        self,
        account_id: uuid.UUID,
        amount: str,
        txn_type: str | None = "purchase",
        *,
        direction: str = DEBIT,
        day: dt.date = DEC,
        merchant: str | None = None,
        category_name: str | None = None,
        aed: str | None = None,
        status: bool = True,
        **values: Any,
    ) -> uuid.UUID:
        """One statement row. `status`: work out its spend status now (as the rules do)."""
        with user_session(self.user_id) as db:
            account = db.get_one(Account, account_id)
            row = Transaction(
                user_id=self.user_id,
                statement_id=self.statements[account_id],
                account_id=account_id,
                row_no=self._next_row(account_id),
                page_no=1,
                amount_page_no=1,
                txn_date=day,
                description_raw=(merchant or "ROW").upper(),
                amount=D(amount),
                direction=direction,
                currency=account.currency,
                amount_aed=D(aed or amount),
                txn_type=txn_type,
                merchant=merchant,
                category_id=category(category_name) if category_name else None,
                **values,
            )
            db.add(row)
            db.flush()
            if status:
                spend.apply(db, self.user_id, [row])
            db.commit()
            return row.id

    def _next_row(self, account_id: uuid.UUID) -> int:
        self.rows[account_id] = self.rows.get(account_id, 0) + 1
        return self.rows[account_id]

    def restatus(self, *ids: uuid.UUID) -> None:
        with user_session(self.user_id) as db:
            rows = db.scalars(select(Transaction).where(Transaction.id.in_(ids))).all()
            spend.apply(db, self.user_id, rows)
            db.commit()


def link(user_id: uuid.UUID, invoice_id: uuid.UUID, txn_id: uuid.UUID, allocated: str) -> None:
    with user_session(user_id) as db:
        db.add(
            PaymentLink(
                user_id=user_id,
                invoice_id=invoice_id,
                txn_id=txn_id,
                allocated_amount=D(allocated),
                score=D("0.95"),
                status="auto",
            )
        )
        db.commit()


def lines(user_id: uuid.UUID) -> list[tuple[str, Decimal, str | None]]:
    """The user's ledger lines: (kind, AED to the fils, category name), sorted."""
    ledger = SPEND_LEDGER.c
    with user_session(user_id) as db:
        rows = db.execute(
            select(ledger.kind, ledger.aed, Category.name).outerjoin(
                Category, Category.id == ledger.category_id
            )
        ).all()
    return sorted((kind, aed.quantize(D("0.01")), name) for kind, aed, name in rows)


def total(user_id: uuid.UUID) -> Decimal:
    return sum((aed for _, aed, _ in lines(user_id)), D(0))


# --- Invoices and the transactions that paid them ---


def test_a_transaction_linked_to_an_invoice_counts_once(asha: User) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    invoice = add_invoice(asha.id, date=DEC, total="100.00")
    charge = books.row(card, "100.00", merchant="Carrefour", category_name="Groceries")
    link(asha.id, invoice, charge, "100.00")
    # The invoice gives the amount and categories; the charge adds nothing, and no fee.
    assert lines(asha.id) == [("invoice", D("100.00"), None)]


def test_a_foreign_currency_charge_adds_fx_and_bank_fees(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    groceries = category("Groceries")
    invoice = add_invoice(
        asha.id,
        date=DEC,
        total="100.00",
        aed="367.25",
        currency="USD",
        country="US",
        lines=[("100.00", groceries)],
    )
    charge = books.row(
        card, "374.60", foreign_amount=D("100.00"), foreign_currency="USD", merchant="Amazon"
    )
    link(asha.id, invoice, charge, "374.60")
    # Counted at what was charged: the invoice at the reference rate, the rest as a fee line.
    assert lines(asha.id) == [
        ("fx_fee", D("7.35"), "Bank and transfer fees"),
        ("invoice", D("367.25"), None),
    ]
    body = client.get("/overview", params={"date_from": "2026-12-01"}).json()
    assert body["cards"]["in_range"]["aed"] == "374.60"
    assert body["cards"]["purchase_count"] == 1
    assert {c["name"]: c["amount"]["aed"] for c in body["categories"]["items"]} == {
        "Groceries": "367.25",
        "Bank and transfer fees": "7.35",
    }


def test_a_charge_in_the_invoices_own_currency_adds_no_fee(asha: User) -> None:
    """INR paid from an INR account: the AED amounts differ only by their conversion days."""
    books = Books(asha.id)
    savings = books.account(currency="INR", bank="HDFC Bank")
    invoice = add_invoice(asha.id, date=DEC, total="4197.90", aed="178.41", currency="INR")
    charge = books.row(savings, "4197.90", aed="167.02")
    link(asha.id, invoice, charge, "4197.90")
    assert lines(asha.id) == [("invoice", D("178.41"), None)]


def test_a_charge_matched_by_its_aed_amount_counts_what_was_charged(asha: User) -> None:
    """No foreign amount printed: the link covers the invoice through the AED amounts."""
    books = Books(asha.id)
    card = books.account("credit_card")
    invoice = add_invoice(asha.id, date=DEC, total="1000.00", aed="44.00", currency="INR")
    cheaper = books.row(card, "43.50")
    link(asha.id, invoice, cheaper, "43.50")
    # Within the FX tolerance the charge pays all of it: a bank rate better than the reference.
    assert total(asha.id) == D("43.50")
    assert lines(asha.id) == [
        ("fx_fee", D("-0.50"), "Bank and transfer fees"),
        ("invoice", D("44.00"), None),
    ]


def test_a_charge_split_over_invoices_and_its_rest(asha: User) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    first = add_invoice(asha.id, date=DEC, total="60.00")
    second = add_invoice(asha.id, date=DEC, total="40.00")
    charge = books.row(card, "150.00", merchant="Amazon", category_name="Home")
    link(asha.id, first, charge, "60.00")
    link(asha.id, second, charge, "40.00")
    # What no invoice explains stays statement-only spend.
    assert lines(asha.id) == [
        ("invoice", D("40.00"), None),
        ("invoice", D("60.00"), None),
        ("statement", D("50.00"), "Home"),
    ]


def test_an_invoice_paid_two_ways(asha: User) -> None:
    """Half by card, half by a gift card that's no transaction: the card's half is covered."""
    books = Books(asha.id)
    card = books.account("credit_card")
    invoice = add_invoice(asha.id, date=DEC, total="200.00")
    charge = books.row(card, "100.00")
    link(asha.id, invoice, charge, "100.00")
    assert lines(asha.id) == [("invoice", D("200.00"), None)]


def test_suggestions_and_rejected_links_pay_nothing(asha: User) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    invoice = add_invoice(asha.id, date=DEC, total="100.00")
    charge = books.row(card, "100.00", merchant="Carrefour", category_name="Groceries")
    link(asha.id, invoice, charge, "100.00")
    with user_session(asha.id) as db:
        db.execute(update(PaymentLink).values(status="suggested"))
        db.commit()
    assert total(asha.id) == D("200.00")  # counted twice until the user links them


def test_an_invoice_with_no_transaction(asha: User) -> None:
    add_invoice(asha.id, date=DEC, total="75.00")
    add_invoice(asha.id, date=DEC, total="20.00", converted=False)  # no rate yet: left out
    assert lines(asha.id) == [("invoice", D("75.00"), None)]


def test_a_transaction_with_no_invoice(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    books.row(card, "7500.00", merchant="Dubai Holding", category_name="Home")
    assert lines(asha.id) == [("statement", D("7500.00"), "Home")]
    body = client.get("/overview", params={"date_from": "2026-12-01"}).json()
    assert [(r["kind"], r["invoice_id"], r["merchant"]) for r in body["recent"]] == [
        ("statement", None, "Dubai Holding")
    ]
    assert [(m["id"], m["name"]) for m in body["merchants"]] == [(None, "Dubai Holding")]


# --- Payment proofs ---


def _proof(user_id: uuid.UUID, total_: str, *, counts: bool) -> uuid.UUID:
    proof = add_invoice(user_id, date=DEC, total=total_)
    with user_session(user_id) as db:
        db.execute(
            update(Invoice)
            .where(Invoice.id == proof)
            .values(doc_kind="payment_proof", counts_in_totals=counts)
        )
        db.commit()
    return proof


def test_a_payment_proof_matched_to_an_invoice_is_not_counted_again(asha: User) -> None:
    add_invoice(asha.id, date=DEC, total="90.00")
    _proof(asha.id, "90.00", counts=False)  # S-18.2 matched it to the invoice
    assert lines(asha.id) == [("invoice", D("90.00"), None)]


def test_a_payment_proof_with_no_invoice_is_spend(asha: User) -> None:
    _proof(asha.id, "45.00", counts=True)
    assert lines(asha.id) == [("invoice", D("45.00"), None)]


# --- Money back ---


def test_refunds_are_negative(asha: User) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    add_invoice(asha.id, date=DEC, total="-30.00")  # a credit note, stored negative
    books.row(card, "25.00", "refund", direction=CREDIT, category_name="Fashion")
    books.row(card, "5.00", "purchase", direction=CREDIT, category_name="Other")  # cashback
    assert lines(asha.id) == [
        ("invoice", D("-30.00"), None),
        ("statement", D("-25.00"), "Fashion"),
        ("statement", D("-5.00"), "Other"),
    ]


# --- Left out ---


def test_own_transfers_card_payments_and_investments_are_excluded(asha: User) -> None:
    books = Books(asha.id)
    current, card, savings = books.account(), books.account("credit_card"), books.account()
    out = books.row(current, "2000.00", "card_payment")
    paid = books.row(card, "2000.00", "card_payment", direction=CREDIT)
    moved = books.row(current, "500.00", "own_transfer")
    arrived = books.row(savings, "500.00", "own_transfer", direction=CREDIT)
    books.row(current, "1000.00", "investment")
    with user_session(asha.id) as db:
        db.add_all(
            [
                TransferPair(
                    user_id=asha.id, debit_txn_id=out, credit_txn_id=paid, kind="card_payment"
                ),
                TransferPair(
                    user_id=asha.id, debit_txn_id=moved, credit_txn_id=arrived, kind="own_transfer"
                ),
            ]
        )
        db.commit()
    assert lines(asha.id) == []


def test_a_cross_currency_transfer_counts_its_cost(asha: User) -> None:
    books = Books(asha.id)
    aed, inr = books.account(), books.account(currency="INR", bank="HDFC Bank")
    sent = books.row(aed, "1000.00", "own_transfer", day=dt.date(2026, 12, 4))
    received = books.row(
        inr, "22400.00", "own_transfer", direction=CREDIT, aed="985.60", day=dt.date(2026, 12, 5)
    )
    with user_session(asha.id) as db:
        db.add(
            TransferPair(
                user_id=asha.id,
                debit_txn_id=sent,
                credit_txn_id=received,
                kind="cross_currency",
                cost_aed=D("14.40"),
            )
        )
        db.commit()
    assert lines(asha.id) == [("transfer_cost", D("14.40"), "Bank and transfer fees")]
    ledger = SPEND_LEDGER.c
    with user_session(asha.id) as db:
        assert db.scalar(select(ledger.day)) == dt.date(2026, 12, 4)  # on the debit


def test_instalments_duplicates_and_reversals_are_excluded(asha: User) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    purchase = books.row(card, "3000.00", merchant="Sharaf DG", category_name="Electronics")
    books.row(card, "500.00", "instalment", instalment_of_id=purchase)
    books.row(card, "3000.00", duplicate_of_id=purchase, status=True)
    charge = books.row(card, "80.00", status=False)
    books.row(card, "80.00", "refund", direction=CREDIT, reversal_of_id=charge)
    books.restatus(charge)
    # An instalment whose purchase isn't found yet is counted, flagged.
    books.row(card, "250.00", "instalment")
    assert lines(asha.id) == [
        ("statement", D("250.00"), None),
        ("statement", D("3000.00"), "Electronics"),
    ]


def test_income_is_never_a_line(asha: User) -> None:
    books = Books(asha.id)
    current = books.account()
    books.row(current, "25000.00", "salary", direction=CREDIT)
    books.row(current, "40.00", "interest", direction=CREDIT)
    books.row(current, "300.00", "income_other", direction=CREDIT)
    books.row(current, "12.00", "interest", category_name="Bank and transfer fees")  # charged
    assert lines(asha.id) == [("statement", D("12.00"), "Bank and transfer fees")]


def test_money_sent_to_others(asha: User) -> None:
    books = Books(asha.id)
    current = books.account()
    books.row(
        current,
        "400.00",
        "sent_to_others",
        merchant="Ravi Kumar",
        category_name="Transfers to others",
    )
    with user_session(asha.id) as db:
        db.add(
            Payee(
                user_id=asha.id,
                name="Mum",
                pattern=pattern_of("Lata Menon"),
                kind="family",
                counts_as_spend=False,
            )
        )
        db.commit()
    books.row(current, "1500.00", "sent_to_others", merchant="Lata Menon")  # switched off
    assert lines(asha.id) == [("statement", D("400.00"), "Transfers to others")]


def test_a_probable_own_transfer_waits(asha: User) -> None:
    books = Books(asha.id)
    current = books.account()
    row = books.row(current, "5000.00", "own_transfer", status=False)
    with user_session(asha.id) as db:
        db.add(TransferPrompt(user_id=asha.id, txn_id=row, bank="HDFC Bank", last4="7788"))
        db.commit()
    books.restatus(row)
    assert lines(asha.id) == []
    # "Not mine": sent to others, and counted.
    with user_session(asha.id) as db:
        db.execute(text("DELETE FROM transfer_prompts"))
        db.execute(update(Transaction).values(txn_type="sent_to_others", txn_type_source="user"))
        db.commit()
    books.restatus(row)
    assert total(asha.id) == D("5000.00")


def test_cash_withdrawals_count_under_cash(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    current = books.account()
    books.row(current, "500.00", "cash_withdrawal", category_name="Cash")
    receipt = add_invoice(asha.id, date=DEC, total="120.00")
    with user_session(asha.id) as db:
        db.execute(update(Invoice).where(Invoice.id == receipt).values(payment_method="cash"))
        db.commit()
    assert lines(asha.id) == [("cash", D("380.00"), "Cash"), ("invoice", D("120.00"), None)]
    body = client.get("/overview", params={"date_from": "2026-12-01"}).json()
    assert body["cards"]["in_range"]["aed"] == "500.00"
    assert [(c["name"], c["amount"]["aed"]) for c in body["categories"]["items"]] == [
        ("Cash (unaccounted)", "380.00"),
        (None, "120.00"),
    ]


def test_a_wallet_top_up_unless_the_wallet_is_an_account(asha: User) -> None:
    books = Books(asha.id)
    current = books.account()
    topup = books.row(current, "150.00", "wallet_topup", merchant="Careem Pay")
    assert lines(asha.id) == [("statement", D("150.00"), None)]
    books.account("wallet", bank="Careem Pay")
    books.restatus(topup)
    assert lines(asha.id) == []


def test_a_row_not_typed_yet_waits(asha: User) -> None:
    books = Books(asha.id)
    books.row(books.account(), "60.00", None)
    assert lines(asha.id) == []


# --- The dashboards read the same lines ---


def test_insights_recurring_and_trips_see_statement_only_spend(
    asha: User, client: TestClient
) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    # Rent with no invoice, three months running: a monthly subscription-like payment.
    for day in (dt.date(2026, 10, 1), dt.date(2026, 11, 1), dt.date(2026, 12, 1)):
        books.row(card, "7500.00", merchant="Dubai Holding", category_name="Home", day=day)
    # A meal out with no receipt.
    books.row(card, "180.00", merchant="Zuma", category_name="Dining")

    subscriptions = client.get("/recurring").json()["subscriptions"]
    rent = [s for s in subscriptions["items"] if s["name"] == "Dubai Holding"]
    assert len(rent) == 1
    assert (rent[0]["period"], rent[0]["charges"], rent[0]["last_invoice_id"]) == (
        "monthly",
        3,
        None,
    )

    dining = client.get("/insights/dining", params={"date_from": "2026-12-01"}).json()
    assert (dining["spend"]["aed"], dining["visits"]) == ("180.00", 1)
    merchants = client.get("/insights/merchants", params={"date_from": "2026-10-01"}).json()
    assert [(m["id"], m["name"], m["spend"]["aed"]) for m in merchants["merchants"]] == [
        (None, "Dubai Holding", "22500.00"),
        (None, "Zuma", "180.00"),
    ]


def test_each_user_sees_only_their_own_lines(asha: User, db: Session) -> None:
    ben = make_user(db, email="ben@example.com", name="Ben Thomas")
    books = Books(ben.id)
    books.row(books.account(), "90.00", merchant="Carrefour")
    add_invoice(ben.id, date=DEC, total="10.00")
    add_invoice(asha.id, date=DEC, total="20.00")
    assert lines(asha.id) == [("invoice", D("20.00"), None)]
    assert total(ben.id) == D("100.00")
    with user_session(asha.id) as scoped:
        assert scoped.scalar(text("SELECT count(*) FROM spend_ledger")) == 1


# --- The demo month, worked out another way (acceptance) ---

DEMO_PASSWORD = "demo password for tests"  # noqa: S105 - test value
DEMO_TODAY = dt.date(2026, 12, 19)
NOVEMBER = {"start": dt.date(2026, 11, 1), "end": dt.date(2026, 11, 30)}
# Per transaction rather than per invoice: an invoice paid by a linked charge in another currency
# counts that charge (on the invoice's day), any other invoice its own AED amount, and every other
# statement row that counts its own. The demo's links each pay one invoice with a whole charge.
BY_HAND = """
    WITH counted AS (
        SELECT i.id, i.grand_total_aed AS aed, i.currency,
               coalesce(i.date, (d.created_at AT TIME ZONE 'UTC')::date) AS day
        FROM invoices i JOIN documents d ON d.id = i.document_id
        WHERE i.user_id = :user AND d.status IN ('processed', 'needs_review')
          AND i.counts_in_totals AND i.grand_total_aed IS NOT NULL
    ),
    linked AS (
        SELECT DISTINCT pl.invoice_id FROM payment_links pl
        WHERE pl.user_id = :user AND pl.status IN ('auto', 'user')
    ),
    invoices AS (
        SELECT coalesce(sum(aed) FILTER (WHERE id NOT IN (SELECT invoice_id FROM linked)), 0)
                   AS unlinked,
               coalesce(sum(aed) FILTER (WHERE id IN (SELECT invoice_id FROM linked)), 0)
                   AS linked_reference,
               count(*) FILTER (WHERE id IN (SELECT invoice_id FROM linked)) AS linked_count
        FROM counted WHERE day BETWEEN :start AND :end
    ),
    charges AS (
        SELECT CASE WHEN t.currency = c.currency THEN c.aed ELSE abs(t.amount_aed) END AS aed
        FROM payment_links pl
        JOIN transactions t ON t.id = pl.txn_id
        JOIN counted c ON c.id = pl.invoice_id
        WHERE pl.status IN ('auto', 'user') AND c.day BETWEEN :start AND :end
    ),
    rows AS (
        SELECT CASE WHEN t.direction = 'debit' THEN 1 ELSE -1 END * abs(t.amount_aed) AS aed
        FROM transactions t
        WHERE t.user_id = :user AND t.spend_status IN ('spend', 'refund')
          AND coalesce(t.txn_date, t.post_date) BETWEEN :start AND :end
          AND t.id NOT IN (SELECT txn_id FROM payment_links WHERE status IN ('auto', 'user'))
          AND t.txn_type IS DISTINCT FROM 'cash_withdrawal'
    ),
    -- The demo bank account's cash withdrawal (S-29.2), in the user's home currency: only what
    -- the month's cash receipts in that currency don't account for counts (§10.3).
    withdrawn AS (
        SELECT sum(t.amount) AS amount, sum(abs(t.amount_aed)) AS aed, max(t.currency) AS currency
        FROM transactions t
        WHERE t.user_id = :user AND t.txn_type = 'cash_withdrawal' AND t.direction = 'debit'
          AND t.spend_status = 'spend'
          AND coalesce(t.txn_date, t.post_date) BETWEEN :start AND :end
    ),
    receipts AS (
        SELECT coalesce(sum(i.grand_total), 0) AS spent
        FROM public.invoices i JOIN documents d ON d.id = i.document_id  -- the table, not the CTE
        WHERE i.user_id = :user AND i.payment_method = 'cash' AND i.counts_in_totals
          AND d.status IN ('processed', 'needs_review')
          AND i.currency = (SELECT currency FROM withdrawn)
          AND coalesce(i.date, (d.created_at AT TIME ZONE 'UTC')::date) BETWEEN :start AND :end
    ),
    cash AS (
        SELECT CASE WHEN w.amount > 0
                    THEN w.aed * (w.amount - least(r.spent, w.amount)) / w.amount
                    ELSE 0 END AS aed
        FROM withdrawn w, receipts r
    )
    SELECT i.unlinked, i.linked_reference, i.linked_count,
           coalesce((SELECT sum(aed) FROM charges), 0) AS charged,
           coalesce((SELECT sum(aed) FROM rows), 0)
               + coalesce((SELECT aed FROM cash), 0) AS statement_only
    FROM invoices i
"""


def test_the_demo_month_adds_up(db: Session, tree: None, owner_engine: Any) -> None:
    from app import demo

    demo.seed_demo(db, DEMO_PASSWORD, DEMO_TODAY)
    for spec in demo.DEMO_USERS:
        with system_session() as system:
            user_id = system.scalar(select(User.id).where(User.email == spec.email))
        assert user_id is not None
        with owner_engine.connect() as conn:
            hand = conn.execute(text(BY_HAND), {"user": user_id, **NOVEMBER}).one()
        # The demo card statement pays invoices whole, one charge each (S-28.1).
        assert hand.linked_count > 0 and hand.statement_only > 0
        expected = hand.unlinked + hand.charged + hand.statement_only
        ledger = SPEND_LEDGER.c
        with user_session(user_id) as scoped:
            found = scoped.scalar(
                select(text("sum(aed)"))
                .select_from(SPEND_LEDGER)
                .where(ledger.day.between(NOVEMBER["start"], NOVEMBER["end"]))
            )
        assert found.quantize(D("0.01")) == expected.quantize(D("0.01")), (spec.email, hand)
        print(  # the figures in the story report
            f"{spec.email}: invoices not linked {hand.unlinked} + charges paying "
            f"{hand.linked_count} invoices {hand.charged} (their invoices at the reference "
            f"rate: {hand.linked_reference}) + statement-only {hand.statement_only} "
            f"= {expected}"
        )

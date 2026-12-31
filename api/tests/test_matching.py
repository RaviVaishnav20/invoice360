"""Matching invoices and the transactions that paid them (S-28.1, architecture §10.4).

First the engine on saved rows: a link whichever side arrives first, the uniqueness rule, running
it again, transactions that never pay an invoice, payment proofs, and the user's other links left
alone. Then the triggers end to end: a bill uploaded through the pipeline (recorded answers, no AI
service) links to a statement's charge, editing its amount drops the link, and deleting one of two
equal bills links the other. Then the command line and isolation.

No test calls an AI service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents.duplicates import check_document, confirm_duplicate
from app.matching.__main__ import main as matching_cli
from app.matching.engine import link_transactions, refresh_links
from app.models import (
    Document,
    DocumentStatus,
    Invoice,
    Merchant,
    PaymentLink,
    Statement,
    Transaction,
    User,
)
from app.models.payment_link import LinkStatus
from app.pipeline.save import normalise_merchant_name
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.test_categories import load_migration
from tests.test_invoice_edit import form
from tests.test_payment_proofs import BILL, BILL_TRIAGE, answers, photo
from tests.test_transfers import Book

CARD = "credit_card"
DEBIT, CREDIT = "debit", "credit"
NOV = dt.date(2026, 11, 3)
AUTO, SUGGESTED = LinkStatus.AUTO.value, LinkStatus.SUGGESTED.value
CARD_BILL = {**BILL, "payment_method": "card"}  # Example Grill, 2025-05-17, AED 173.25


@pytest.fixture
def tree(db: Session) -> None:
    with system_session() as system:
        load_migration().seed(system.connection())
        system.commit()


@pytest.fixture
def asha(db: Session, tree: None) -> User:
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


def bill(
    user_id: uuid.UUID,
    merchant: str,
    total: str,
    day: dt.date = NOV,
    *,
    currency: str = "AED",
    total_aed: str | None = None,
    card_last4: str | None = None,
    payment_method: str | None = "card",
    doc_kind: str = "receipt",
    status: DocumentStatus = DocumentStatus.PROCESSED,
    match: bool = True,
) -> uuid.UUID:
    """A finished invoice at `merchant`, saved straight to the database, then matched (as the
    pipeline does when a document finishes) unless `match` is false."""
    with user_session(user_id) as db:
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename="bill.jpg",
            mime="image/jpeg",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status=status,
            doc_kind=doc_kind,
        )
        db.add(document)
        db.flush()
        normalised = normalise_merchant_name(merchant)
        found = db.scalar(select(Merchant).where(Merchant.normalised_name == normalised))
        if found is None:
            found = Merchant(name=merchant, normalised_name=normalised, country="AE")
            db.add(found)
            db.flush()
        invoice = Invoice(
            user_id=user_id,
            document_id=document.id,
            merchant_id=found.id,
            doc_kind=doc_kind,
            date=day,
            country="AE",
            currency=currency,
            grand_total=Decimal(total),
            grand_total_aed=Decimal(total_aed or total),
            payment_method=payment_method,
            card_last4=card_last4,
        )
        db.add(invoice)
        db.commit()
        invoice_id = invoice.id
    if match:
        link_transactions(user_id)
    return invoice_id


def links(user_id: uuid.UUID) -> dict[tuple[uuid.UUID, uuid.UUID], str]:
    with user_session(user_id) as db:
        return {
            (link.invoice_id, link.txn_id): link.status
            for link in db.scalars(select(PaymentLink).where(PaymentLink.user_id == user_id))
        }


def card(book: Book, rows: list[tuple[str, str, str, dt.date]]) -> list[uuid.UUID]:
    """A card statement of the user's ••4821 card with `rows`, saved and typed (rules only)."""
    account = book.account(CARD, "4821")
    return book.statement(account, [(d, Decimal(a), w, day) for d, a, w, day in rows])


# --- Whichever side arrives first ---


def test_the_invoice_first_then_the_statement(asha: User) -> None:
    grill = bill(asha.id, "Example Grill", "173.25")
    assert links(asha.id) == {}

    (charge,) = card(Book(asha.id), [("EXAMPLE GRILL DUBAI AE", "173.25", DEBIT, NOV)])

    assert links(asha.id) == {(grill, charge): AUTO}


def test_the_statement_first_then_the_invoice(asha: User) -> None:
    (charge,) = card(
        Book(asha.id), [("EXAMPLE GRILL DUBAI AE", "173.25", DEBIT, NOV + dt.timedelta(days=2))]
    )
    assert links(asha.id) == {}

    grill = bill(asha.id, "Example Grill", "173.25")

    assert links(asha.id) == {(grill, charge): AUTO}
    with user_session(asha.id) as db:
        link = db.scalars(select(PaymentLink)).one()
        assert (link.allocated_amount, link.score) == (Decimal("173.25"), Decimal("0.970"))


def test_another_currency_links_by_the_printed_foreign_amount_or_the_aed_amounts(
    asha: User,
) -> None:
    book = Book(asha.id)
    account = book.account(CARD, "4821")
    paris, dropbox = book.statement(
        account,
        [
            ("CAFE DE LA PAIX PARIS FR", Decimal("212.00"), DEBIT, NOV),
            ("DROPBOX*7HG2K SAN FRANCISCO US", Decimal("44.95"), DEBIT, NOV),
        ],
    )
    with user_session(asha.id) as db:  # the bank printed the euros of the first
        db.execute(
            update(Transaction)
            .where(Transaction.id == paris)
            .values(foreign_amount=Decimal("51.00"), foreign_currency="EUR")
        )
        db.commit()
    meal = bill(asha.id, "Cafe de la Paix", "51.00", currency="EUR", total_aed="208.00")
    plan = bill(asha.id, "Dropbox", "11.99", currency="USD", total_aed="44.03")  # 2.1% markup
    assert links(asha.id) == {(meal, paris): AUTO, (plan, dropbox): AUTO}


# --- The uniqueness rule ---


def test_two_equal_invoices_for_one_charge_are_only_suggested(asha: User) -> None:
    (charge,) = card(Book(asha.id), [("STARBUCKS COFFEE DUBAI AE", "32.00", DEBIT, NOV)])
    first = bill(asha.id, "Starbucks", "32.00")
    assert links(asha.id) == {(first, charge): AUTO}

    second = bill(asha.id, "Starbucks", "32.00")  # a second coffee, the same day

    assert links(asha.id) == {(first, charge): SUGGESTED, (second, charge): SUGGESTED}


def test_a_copy_marked_as_duplicate_gives_the_charge_back(asha: User) -> None:
    (charge,) = card(Book(asha.id), [("STARBUCKS COFFEE DUBAI AE", "32.00", DEBIT, NOV)])
    first = bill(asha.id, "Starbucks", "32.00")
    second = bill(asha.id, "Starbucks", "32.00")  # the same receipt again
    with user_session(asha.id) as db:
        copy = db.scalar(select(Invoice.document_id).where(Invoice.id == second))
    assert copy is not None

    # The same day and total, nothing else to compare: only suggested (S-36.4), so it still
    # counts; "It's a duplicate" marks it, and the charge goes back to the first.
    assert check_document(asha.id, copy) == []
    with user_session(asha.id) as db:
        confirm_duplicate(db, asha.id, second)
        db.commit()

    assert links(asha.id) == {(first, charge): AUTO}


def test_two_charges_for_two_invoices_each_take_their_own(asha: User) -> None:
    later = NOV + dt.timedelta(days=10)
    one, two = card(
        Book(asha.id),
        [
            ("ENOC 1043 AL BARSHA DUBAI AE", "120.00", DEBIT, NOV + dt.timedelta(days=1)),
            ("ENOC 1043 AL BARSHA DUBAI AE", "120.00", DEBIT, later + dt.timedelta(days=1)),
        ],
    )
    early = bill(asha.id, "ENOC", "120.00")
    late = bill(asha.id, "ENOC", "120.00", later)
    assert links(asha.id) == {(early, one): AUTO, (late, two): AUTO}


def test_charges_inside_each_others_window_are_only_suggested(asha: User) -> None:
    later = NOV + dt.timedelta(days=4)
    one, two = card(
        Book(asha.id),
        [
            ("ENOC 1043 AL BARSHA DUBAI AE", "120.00", DEBIT, NOV),
            ("ENOC 1043 AL BARSHA DUBAI AE", "120.00", DEBIT, later),
        ],
    )
    early = bill(asha.id, "ENOC", "120.00")
    late = bill(asha.id, "ENOC", "120.00", later)
    # The early invoice could have been paid by either charge, so neither link is certain.
    assert links(asha.id) == {
        (early, one): SUGGESTED,
        (early, two): SUGGESTED,
        (late, two): SUGGESTED,
    }


def test_a_different_card_on_the_invoice_rules_the_charge_out(asha: User) -> None:
    card(Book(asha.id), [("EXAMPLE GRILL DUBAI AE", "173.25", DEBIT, NOV)])
    bill(asha.id, "Example Grill", "173.25", card_last4="1111")
    assert links(asha.id) == {}


# --- Running it again ---


def test_running_it_again_changes_nothing(asha: User) -> None:
    card(Book(asha.id), [("EXAMPLE GRILL DUBAI AE", "173.25", DEBIT, NOV)])
    bill(asha.id, "Example Grill", "173.25")
    with user_session(asha.id) as db:
        before = {(link.id, link.status, link.score) for link in db.scalars(select(PaymentLink))}
        again = refresh_links(db, asha.id)
        db.commit()
        after = {(link.id, link.status, link.score) for link in db.scalars(select(PaymentLink))}
    assert (again.added, again.removed, again.changed) == (0, 0, 0)
    assert before == after and len(after) == 1


# --- What never takes part ---


@pytest.mark.parametrize(
    ("txn_type", "spend_status", "excluded_reason"),
    [
        ("own_transfer", "excluded", "own_transfer"),
        ("card_payment", "excluded", "card_payment"),
        ("cash_withdrawal", "spend", None),
        ("instalment", "excluded", "instalment"),
        ("purchase", "excluded", "duplicate"),
        ("salary", "income", None),
    ],
)
def test_rows_that_never_pay_an_invoice(
    asha: User, txn_type: str, spend_status: str, excluded_reason: str | None
) -> None:
    (charge,) = card(Book(asha.id), [("EXAMPLE GRILL DUBAI AE", "173.25", DEBIT, NOV)])
    with user_session(asha.id) as db:
        db.execute(
            update(Transaction)
            .where(Transaction.id == charge)
            .values(
                txn_type=txn_type,
                txn_type_source="user",
                spend_status=spend_status,
                excluded_reason=excluded_reason,
            )
        )
        db.commit()
    bill(asha.id, "Example Grill", "173.25")
    assert links(asha.id) == {}


def test_credits_cash_receipts_refunds_and_unfinished_documents_never_take_part(
    asha: User,
) -> None:
    card(
        Book(asha.id),
        [
            ("EXAMPLE GRILL DUBAI AE", "50.00", CREDIT, NOV),  # money back, not a payment
            ("EXAMPLE GRILL DUBAI AE", "60.00", DEBIT, NOV),
            ("EXAMPLE GRILL DUBAI AE", "70.00", DEBIT, NOV),
            ("EXAMPLE GRILL DUBAI AE", "80.00", DEBIT, NOV),
        ],
    )
    bill(asha.id, "Example Grill", "50.00")
    bill(asha.id, "Example Grill", "60.00", payment_method="cash")
    bill(asha.id, "Example Grill", "70.00", doc_kind="refund")
    bill(asha.id, "Example Grill", "80.00", status=DocumentStatus.EXTRACTING)
    assert links(asha.id) == {}


# --- Payment proofs ---


def test_a_proof_that_counts_links_and_one_linked_to_its_invoice_doesnt(asha: User) -> None:
    (charge,) = card(Book(asha.id), [("EXAMPLE GRILL DUBAI AE", "173.25", DEBIT, NOV)])
    proof = bill(asha.id, "Example Grill", "173.25", doc_kind="payment_proof")
    assert links(asha.id) == {(proof, charge): AUTO}

    # Its bill arrives: the proof is linked to it and stops counting (S-18.2), the bill pays.
    grill = bill(asha.id, "Example Grill", "173.25", match=False)
    with user_session(asha.id) as db:
        db.execute(
            update(Invoice)
            .where(Invoice.id == proof)
            .values(counts_in_totals=False, linked_invoice_id=grill)
        )
        db.commit()
    link_transactions(asha.id)
    assert links(asha.id) == {(grill, charge): AUTO}


# --- The triggers, end to end ---


def grill_charge(book: Book, day: dt.date) -> uuid.UUID:
    (charge,) = card(book, [("EXAMPLE GRILL DUBAI AE", "173.25", DEBIT, day)])
    return charge


def invoice_of(user_id: uuid.UUID, document_id: uuid.UUID) -> uuid.UUID:
    with user_session(user_id) as db:
        return db.scalars(select(Invoice.id).where(Invoice.document_id == document_id)).one()


def test_an_uploaded_bill_links_and_editing_its_amount_unlinks_it(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    charge = grill_charge(Book(asha.id), dt.date(2025, 5, 18))  # BILL: 2025-05-17, AED 173.25
    answers(monkeypatch, (BILL_TRIAGE, CARD_BILL))
    document = photo(asha_client)
    grill = invoice_of(asha.id, document)
    assert links(asha.id) == {(grill, charge): AUTO}

    detail = asha_client.get(f"/invoices/{grill}").json()
    response = asha_client.put(f"/invoices/{grill}", json=form(detail, grand_total="180.00"))
    assert response.status_code == 200, response.text
    assert links(asha.id) == {}

    response = asha_client.put(f"/invoices/{grill}", json=form(detail, grand_total="173.25"))
    assert response.status_code == 200, response.text
    assert links(asha.id) == {(grill, charge): AUTO}


def test_deleting_one_of_two_equal_bills_links_the_other(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    charge = grill_charge(Book(asha.id), dt.date(2025, 5, 18))
    answers(
        monkeypatch, (BILL_TRIAGE, CARD_BILL), (BILL_TRIAGE, {**CARD_BILL, "invoice_no": "8812"})
    )
    first, second = photo(asha_client), photo(asha_client)
    one, two = invoice_of(asha.id, first), invoice_of(asha.id, second)
    assert links(asha.id) == {(one, charge): SUGGESTED, (two, charge): SUGGESTED}

    assert asha_client.delete(f"/documents/{second}").status_code == 204

    assert links(asha.id) == {(one, charge): AUTO}


def test_deleting_the_statement_drops_its_links(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    grill_charge(Book(asha.id), dt.date(2025, 5, 18))
    answers(monkeypatch, (BILL_TRIAGE, CARD_BILL))
    photo(asha_client)
    assert len(links(asha.id)) == 1
    with user_session(asha.id) as db:
        statement = db.scalars(select(Statement.document_id)).one()
    assert asha_client.delete(f"/documents/{statement}").status_code == 204
    assert links(asha.id) == {}


# --- The command line ---


def test_refresh_and_report_from_the_command_line(
    asha: User, capsys: pytest.CaptureFixture[str]
) -> None:
    card(Book(asha.id), [("EXAMPLE GRILL DUBAI AE", "173.25", DEBIT, NOV)])
    bill(asha.id, "Example Grill", "173.25", match=False)
    bill(asha.id, "Starbucks", "18.00", match=False)  # never charged
    assert links(asha.id) == {}

    assert matching_cli(["refresh", "--email", asha.email]) == 0
    assert "1 linked, 0 suggested" in capsys.readouterr().out
    assert len(links(asha.id)) == 1

    with user_session(asha.id) as db:  # a statement of November gives the report its month
        db.execute(update(Statement).values(period_end=dt.date(2026, 11, 30)))
        db.commit()
    assert matching_cli(["report", "--email", asha.email]) == 0
    out = capsys.readouterr().out
    assert "November 2026: 2 card-paid invoices, 1 linked (50.0%), 0 suggested, 1 missed" in out
    assert "Starbucks" in out and "Example Grill" not in out  # only the ones not linked
    assert matching_cli(["report", "--email", "nobody@example.com"]) == 1


# --- Isolation ---


def test_payment_links_are_isolated(asha: User) -> None:
    def make_link(db: Session, user_id: uuid.UUID) -> uuid.UUID:
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename="s.pdf",
            mime="application/pdf",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status="processed",
            doc_kind="card_statement",
        )
        receipt = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename="r.jpg",
            mime="image/jpeg",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status="processed",
        )
        db.add_all([document, receipt])
        db.flush()
        statement = Statement(
            user_id=user_id, document_id=document.id, account_type="credit_card", page_count=1
        )
        invoice = Invoice(user_id=user_id, document_id=receipt.id, grand_total=Decimal("10.00"))
        db.add_all([statement, invoice])
        db.flush()
        txn = Transaction(
            user_id=user_id,
            statement_id=statement.id,
            row_no=1,
            page_no=1,
            amount_page_no=1,
            amount=Decimal("10.00"),
            direction=DEBIT,
        )
        db.add(txn)
        db.flush()
        link = PaymentLink(
            user_id=user_id,
            invoice_id=invoice.id,
            txn_id=txn.id,
            allocated_amount=Decimal("10.00"),
            score=Decimal("0.950"),
            status=AUTO,
        )
        db.add(link)
        db.flush()
        return link.id

    assert_isolated("payment_links", make_link)

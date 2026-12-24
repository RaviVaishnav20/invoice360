"""Grouping a Gmail review page and the "already known" markers (S-31.3, architecture §8.3):
group keys from the order number or PNR, the best email of a group ticked, emails already imported,
bills matching an invoice the user has, payments for one, and the page API showing all of it.
The AI is never called: `fake_email_label` answers instead."""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import user_session
from app.google import grouping
from app.google.grouping import (
    ALREADY_IMPORTED,
    MATCHES_INVOICE,
    PAYS_INVOICE,
    KnownInvoice,
    Member,
    group_key,
    invoice_marker,
    leads,
)
from app.google.label import label_page
from app.llm.base import LLMProviderError
from app.models import Document, DocumentStatus, Invoice, MailMessage, Merchant, User
from app.models.invoice import REFUND
from app.registry.admin import system_session
from tests import test_mail_review as mail_review_tests
from tests.pipeline_helpers import Answer, fake_email_label
from tests.test_mail_label import labelled, save_page

asha = mail_review_tests.asha
asha_client = mail_review_tests.asha_client
ben = mail_review_tests.ben

DAY = dt.datetime(2026, 12, 1, 9, tzinfo=dt.UTC)
PDF = {
    "filename": "invoice.pdf",
    "mime_type": "application/pdf",
    "size": 1000,
    "attachment_id": "a1",
    "encrypted": False,
}


def mail(subject: str, **fields: Any) -> dict[str, Any]:
    """One email of a saved page (synthetic)."""
    return {
        "from_name": "Shop",
        "from_email": "orders@shop.example",
        "subject": subject,
        "snippet": subject,
        "body_text": subject,
        "attachments": [],
        **fields,
    }


def answer(item: int, kind: str, **fields: Any) -> dict[str, Any]:
    """The quick read of email number `item`."""
    return {
        "item": item,
        "kind": kind,
        "merchant": None,
        "amount": None,
        "currency": None,
        "key_detail": None,
        "reference": None,
        "bank": None,
        "last4": None,
        "reason": "Synthetic",
        "confidence": "high",
        **fields,
    }


AMAZON_EMAILS = [
    mail("Your Amazon.ae order 405-1234567", sent_at=DAY),
    mail("Shipped: Anker charger", sent_at=DAY + dt.timedelta(days=1)),
    mail(
        "Tax invoice for order 405-1234567", sent_at=DAY + dt.timedelta(days=2), attachments=[PDF]
    ),
]
AMAZON_ANSWER = {
    "items": [
        answer(1, "receipt", merchant="Amazon.ae", amount="129.00", currency="AED",
               reference="405-1234567"),
        answer(2, "shipping_update", merchant="Amazon.ae", reference="405 1234567"),
        answer(3, "invoice", merchant="Amazon.ae", amount="129.00", currency="AED",
               reference="#405-1234567"),
    ]
}  # fmt: skip


def merchant(name: str) -> uuid.UUID:
    with system_session() as db:
        found = db.scalar(select(Merchant.id).where(Merchant.normalised_name == name.lower()))
        if found is None:
            row = Merchant(name=name, normalised_name=name.lower(), country="AE")
            db.add(row)
            db.commit()
            found = row.id
        return found


def add_invoice(
    user_id: uuid.UUID,
    name: str,
    total: str,
    date: dt.date,
    *,
    currency: str = "AED",
    refund: bool = False,
    status: DocumentStatus = DocumentStatus.PROCESSED,
) -> uuid.UUID:
    merchant_id = merchant(name)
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
        amount = Decimal(total)
        invoice = Invoice(
            user_id=user_id,
            document_id=document.id,
            merchant_id=merchant_id,
            date=date,
            country="AE",
            currency=currency,
            grand_total=-amount if refund else amount,
            doc_kind=REFUND if refund else "invoice",
        )
        db.add(invoice)
        db.commit()
        return invoice.id


def label(answer: Answer, monkeypatch: pytest.MonkeyPatch, user: User,
          emails: list[dict[str, Any]]) -> list[MailMessage]:  # fmt: skip
    """Save `emails` as page 1, give it the quick read `answer`, and return its rows."""
    fake_email_label(monkeypatch, answer)
    session_id = save_page(user.id, emails, bank_account=None)
    label_page(user.id, session_id, 1)
    return labelled(user.id, session_id)[1]


# --- group keys ---


@pytest.mark.parametrize(
    ("reference", "kind", "key"),
    [
        ("405-1234567", "invoice", "4051234567"),
        ("#405 1234567", "shipping_update", "4051234567"),
        ("xk7p2q", "flight_booking", "XK7P2Q"),
        ("EK500", "boarding_pass", "EK500"),
        ("A12", "receipt", None),  # too short to tell orders apart
        ("--", "receipt", None),
        (None, "invoice", None),
        ("405-1234567", "refund", None),  # money back is never folded into the order
        ("405-1234567", "statement", None),
        ("405-1234567", "promotion", None),
    ],
)
def test_the_group_key_is_the_reference_cleaned(
    reference: str | None, kind: str, key: str | None
) -> None:
    assert group_key({"kind": kind, "reference": reference}) == key


def test_no_label_has_no_group_key() -> None:
    assert group_key(None) is None


def member(kind: str, *, key: str | None = "K1234", pdf: bool = False, day: int = 1,
           position: int = 0) -> Member:  # fmt: skip
    return Member(
        id=uuid.uuid4(),
        group_key=key,
        kind=kind,
        has_pdf=pdf,
        sent_at=dt.datetime(2026, 12, day, tzinfo=dt.UTC),
        position=position,
    )


def test_the_lead_is_the_invoice_then_receipt_then_payment_then_shipping() -> None:
    shipping = member("shipping_update")
    payment = member("payment_confirmation")
    receipt = member("receipt")
    invoice = member("invoice")
    group = [shipping, payment, receipt, invoice]
    assert set(leads(group).values()) == {invoice.id}
    assert set(leads([shipping, payment, receipt]).values()) == {receipt.id}
    assert set(leads([shipping, payment]).values()) == {payment.id}


def test_between_equals_the_pdf_wins_then_the_newest_then_gmails_order() -> None:
    plain_new = member("invoice", day=5)
    with_pdf = member("invoice", pdf=True, day=1)
    assert set(leads([plain_new, with_pdf]).values()) == {with_pdf.id}
    old = member("invoice", day=1)
    new = member("invoice", day=3)
    assert set(leads([old, new]).values()) == {new.id}
    first = member("invoice", position=0)
    second = member("invoice", position=1)
    assert set(leads([second, first]).values()) == {first.id}


def test_an_email_alone_or_without_a_key_has_no_lead() -> None:
    alone = member("invoice", key="AAAAA1")
    loose = [member("invoice", key=None), member("receipt", key=None)]
    assert leads([alone, *loose]) == {}


# --- markers, pure ---


def known(
    total: str = "129.00",
    date: dt.date = dt.date(2026, 12, 1),
    *,
    names: frozenset[str] = frozenset({"amazon"}),
    currency: str = "AED",
    refund: bool = False,
) -> KnownInvoice:
    return KnownInvoice(uuid.uuid4(), date, currency, Decimal(total), refund, names)


def quick(kind: str, amount: str | None = "129.00", merchant: str = "Amazon.ae",
          currency: str = "AED") -> dict[str, Any]:  # fmt: skip
    return {"kind": kind, "merchant": merchant, "amount": amount, "currency": currency}


@pytest.mark.parametrize(
    ("label", "sent", "invoice", "marker"),
    [
        (quick("invoice"), DAY, known(), MATCHES_INVOICE),
        (quick("receipt", merchant="AMAZON"), DAY + dt.timedelta(days=3), known(), MATCHES_INVOICE),
        (quick("flight_booking"), DAY, known(), MATCHES_INVOICE),
        (quick("invoice"), DAY + dt.timedelta(days=4), known(), None),  # too far from the invoice
        (quick("invoice", amount="129.50"), DAY, known(), None),  # another amount
        (quick("invoice", currency="USD"), DAY, known(), None),  # another currency
        (quick("invoice", merchant="noon"), DAY, known(), None),  # another merchant
        (quick("invoice", amount=None), DAY, known(), None),
        (quick("refund"), DAY, known(refund=True), MATCHES_INVOICE),  # a refund matches a refund
        (quick("refund"), DAY, known(), None),  # but never the purchase
        (quick("invoice"), DAY, known(refund=True), None),
        (quick("payment_confirmation"), DAY + dt.timedelta(days=20), known(), PAYS_INVOICE),
        (quick("payment_confirmation"), DAY - dt.timedelta(days=1), known(), PAYS_INVOICE),
        (quick("payment_confirmation"), DAY - dt.timedelta(days=2), known(), None),  # before it
        (quick("payment_confirmation"), DAY + dt.timedelta(days=46), known(), None),
        (quick("payment_confirmation"), DAY, known(refund=True), None),
        (quick("shipping_update"), DAY, known(), None),  # not a bill
        (quick("statement"), DAY, known(), None),
    ],
)
def test_invoice_markers(
    label: dict[str, Any], sent: dt.datetime, invoice: KnownInvoice, marker: str | None
) -> None:
    assert invoice_marker(label, sent, [invoice]) == marker


def test_an_invoice_without_merchant_names_never_matches() -> None:
    assert invoice_marker(quick("invoice"), DAY, [known(names=frozenset())]) is None


def test_only_an_imported_email_is_already_imported() -> None:
    assert grouping.markers(quick("invoice"), DAY, "done", []) == [ALREADY_IMPORTED]
    assert grouping.markers(quick("invoice"), DAY, "queued", []) == []
    assert grouping.markers(quick("invoice"), DAY, "failed", []) == []
    assert grouping.markers(quick("invoice"), DAY, None, []) == []
    assert grouping.markers(quick("invoice"), DAY, "done", [known()]) == [
        ALREADY_IMPORTED,
        MATCHES_INVOICE,
    ]


# --- a labelled page ---


def test_three_emails_for_one_amazon_order_are_one_row_with_the_invoice_ticked(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_email_label(monkeypatch, AMAZON_ANSWER)
    session_id = save_page(asha.id, AMAZON_EMAILS, bank_account=None)
    label_page(asha.id, session_id, 1)

    _, rows = labelled(asha.id, session_id)
    assert [r.group_key for r in rows] == ["4051234567"] * 3
    assert [r.ticked for r in rows] == [False, False, True]
    assert [r.markers for r in rows] == [[], [], []]

    response = asha_client.get(f"/mail/sessions/{session_id}/pages/1")
    assert response.status_code == 200, response.text
    messages = response.json()["messages"]
    invoice_id = str(rows[2].id)
    assert [m["group_lead_id"] for m in messages] == [invoice_id] * 3
    assert [m["ticked"] for m in messages] == [False, False, True]
    assert messages[2]["label"]["reference"] == "#405-1234567"
    assert messages[0]["group_key"] == "4051234567"


def test_a_group_whose_best_email_isnt_ticked_has_nothing_ticked(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    emails = [mail("Shipped"), mail("Out for delivery")]
    reply = {
        "items": [
            answer(1, "shipping_update", reference="N-88812"),
            answer(2, "shipping_update", reference="N-88812"),
        ]
    }
    rows = label(reply, monkeypatch, asha, emails)
    assert [r.ticked for r in rows] == [False, False]
    assert rows[0].group_key == "N88812"


def test_other_orders_and_refunds_stay_apart(monkeypatch: pytest.MonkeyPatch, asha: User) -> None:
    emails = [mail("Order A"), mail("Order B"), mail("Refund for order A")]
    reply = {
        "items": [
            answer(1, "invoice", merchant="Shop", amount="10.00", currency="AED",
                   reference="ORDER-111"),
            answer(2, "invoice", merchant="Shop", amount="20.00", currency="AED",
                   reference="ORDER-222"),
            answer(3, "refund", merchant="Shop", amount="10.00", currency="AED",
                   reference="ORDER-111"),
        ]
    }  # fmt: skip
    rows = label(reply, monkeypatch, asha, emails)
    assert [r.ticked for r in rows] == [True, True, True]
    assert [r.group_key for r in rows] == ["ORDER111", "ORDER222", None]


def test_a_bill_the_user_has_is_marked_and_unticked(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    add_invoice(asha.id, "Amazon", "129.00", dt.date(2026, 11, 30))
    emails = [mail("Tax invoice", sent_at=DAY), mail("Netflix renewed", sent_at=DAY)]
    reply = {
        "items": [
            answer(1, "invoice", merchant="Amazon.ae", amount="129.00", currency="AED"),
            answer(2, "subscription_renewal", merchant="Netflix", amount="56.00", currency="AED"),
        ]
    }
    rows = label(reply, monkeypatch, asha, emails)
    assert [r.markers for r in rows] == [[MATCHES_INVOICE], []]
    assert [r.ticked for r in rows] == [False, True]


def test_a_payment_for_an_imported_bill_is_marked_and_unticked(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    add_invoice(asha.id, "DEWA", "412.50", dt.date(2026, 11, 10))
    emails = [mail("Payment received", sent_at=DAY), mail("Payment received", sent_at=DAY)]
    reply = {
        "items": [
            answer(1, "payment_confirmation", merchant="DEWA", amount="412.50", currency="AED"),
            answer(2, "payment_confirmation", merchant="DEWA", amount="398.00", currency="AED"),
        ]
    }
    rows = label(reply, monkeypatch, asha, emails)
    assert [r.markers for r in rows] == [[PAYS_INVOICE], []]
    assert [r.ticked for r in rows] == [False, True]


def test_only_the_users_own_finished_invoices_count(
    monkeypatch: pytest.MonkeyPatch, asha: User, ben: User
) -> None:
    add_invoice(ben.id, "Amazon", "129.00", dt.date(2026, 12, 1))  # Ben's, not Asha's
    add_invoice(asha.id, "Amazon", "129.00", dt.date(2026, 12, 1), status=DocumentStatus.FAILED)
    reply = {"items": [answer(1, "invoice", merchant="Amazon", amount="129.00", currency="AED")]}
    rows = label(reply, monkeypatch, asha, [mail("Tax invoice", sent_at=DAY)])
    assert rows[0].markers == []
    assert rows[0].ticked is True


def test_an_email_imported_before_is_marked_and_keeps_its_tick(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    # Only an import that finished is "already imported" (REVIEW H3): a failed one isn't.
    emails = [
        mail("Tax invoice", decision="processed", import_status="done", ticked_before=True),
        mail("Another invoice", decision="processed", import_status="done", ticked_before=False),
        mail("Skipped invoice", decision="skipped", ticked_before=False),
        mail("Failed invoice", decision="processed", import_status="failed", ticked_before=True),
    ]
    reply = {
        "items": [
            answer(n, "invoice", merchant="Shop", amount="10.00", currency="AED")
            for n in (1, 2, 3, 4)
        ]
    }
    rows = label(reply, monkeypatch, asha, emails)
    assert [r.markers for r in rows] == [[ALREADY_IMPORTED], [ALREADY_IMPORTED], [], []]
    assert [r.ticked for r in rows] == [True, False, False, True]


def test_a_decided_email_in_a_group_keeps_its_tick(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    emails = [
        {**AMAZON_EMAILS[0], "decision": "processed", "ticked_before": True},
        AMAZON_EMAILS[1],
        AMAZON_EMAILS[2],
    ]
    rows = label(AMAZON_ANSWER, monkeypatch, asha, emails)
    # The decided email isn't read again (S-31.5), so it has no reference and stays out of the
    # group; the other two are a group of their own, led by the first.
    assert [r.ticked for r in rows] == [True, True, False]


def test_labelling_a_page_again_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    router = fake_email_label(monkeypatch, AMAZON_ANSWER)
    session_id = save_page(asha.id, AMAZON_EMAILS, bank_account=None)
    label_page(asha.id, session_id, 1)
    first = [(r.group_key, r.markers, r.ticked) for r in labelled(asha.id, session_id)[1]]
    label_page(asha.id, session_id, 1)
    again = [(r.group_key, r.markers, r.ticked) for r in labelled(asha.id, session_id)[1]]
    assert again == first
    assert len(router.requests) == 1


def test_a_failed_quick_read_leaves_no_groups_or_markers(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    rows = label(LLMProviderError("down", status_code=503), monkeypatch, asha, AMAZON_EMAILS)
    assert [(r.group_key, r.markers, r.ticked) for r in rows] == [(None, [], False)] * 3

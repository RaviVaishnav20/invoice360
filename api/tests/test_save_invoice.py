"""Saving extracted invoices as rows: mapping, idempotency, merchants and isolation (S-7.3).

Answers come from recorded fixtures in `fixtures/extract/`; no test calls an AI service.
"""

import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import user_session
from app.models import Correction, Document, DocumentStatus, Invoice, LineItem, Merchant, User
from app.pipeline.extract import extract_document
from app.pipeline.save import normalise_merchant_name, save_invoice
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.pipeline_helpers import (
    extract_fixture,
    fake_extract,
    fake_triage,
    make_document,
    receipt,
    status_of,
    triage_fixture,
    upload,
)

S = DocumentStatus


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def triage_for(
    category: str | None = "grocery", country: str | None = "AE", **more: Any
) -> dict[str, Any]:
    return {**triage_fixture("amazon_invoice"), "category": category, "country": country, **more}


def extracted(
    user_id: uuid.UUID,
    data: dict[str, Any] | str = "grocery_ae",
    triage: dict[str, Any] | None = None,
) -> uuid.UUID:
    """A document already through extraction (as its stage leaves it), not yet saved."""
    document = make_document(user_id, S.EXTRACTING)
    with user_session(user_id) as db:
        row = db.get(Document, document.id)
        assert row is not None
        row.doc_kind = "receipt"
        row.triage = triage if triage is not None else triage_for()
        row.extraction = {
            "data": extract_fixture(data) if isinstance(data, str) else data,
            "prompt_version": "types/generic/v1",
            "schema": {"base": 1, "category": "grocery", "region": "AE"},
            "repaired": False,
            "provisional": True,
        }
        db.commit()
    return document.id


def save(user_id: uuid.UUID, document_id: uuid.UUID) -> uuid.UUID:
    with user_session(user_id) as db:
        document = db.get(Document, document_id)
        assert document is not None
        invoice_id = save_invoice(db, document)
        db.commit()
    return invoice_id


def invoices_of(user_id: uuid.UUID, document_id: uuid.UUID) -> list[Invoice]:
    with user_session(user_id) as db:
        return list(db.scalars(select(Invoice).where(Invoice.document_id == document_id)))


def lines_of(user_id: uuid.UUID, invoice_id: uuid.UUID) -> list[LineItem]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(LineItem).where(LineItem.invoice_id == invoice_id).order_by(LineItem.line_no)
            )
        )


def merchants() -> list[Merchant]:
    with user_session(uuid.uuid4()) as db:  # global table: visible to any scope
        return list(db.scalars(select(Merchant).order_by(Merchant.created_at, Merchant.name)))


# --- Mapping ---


def test_the_pipeline_saves_the_invoice_and_its_lines(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, triage_for("grocery"))
    fake_extract(monkeypatch, "grocery_ae")
    document_id = upload(asha_client, receipt())

    assert status_of(asha.id, document_id) == S.PROCESSED
    [invoice] = invoices_of(asha.id, document_id)
    assert invoice.user_id == asha.id
    assert invoice.doc_kind == "tax_invoice"
    assert invoice.country == "AE"
    assert invoice.currency == "AED"
    assert invoice.grand_total == Decimal("21.00")
    assert invoice.payment_method == "card"
    assert invoice.card_last4 == "9876"
    assert invoice.provisional is True
    assert invoice.raw_extraction == extract_fixture("grocery_ae")
    assert invoice.extras == {
        "category": "grocery",
        "category_fields": {"items_count": 3, "savings": None, "loyalty_points": None},
    }

    first, second = lines_of(asha.id, invoice.id)
    assert (first.line_no, second.line_no) == (1, 2)
    assert first.qty == Decimal("1.2500") and first.unit == "kg"
    assert first.unit_price == Decimal("8.0000")
    assert first.line_total == Decimal("10.00")
    assert first.tax_rate == Decimal("5.00") and first.tax_amount == Decimal("0.50")
    assert first.extras == {"category_fields": {"weighed": True}}
    assert second.extras == {"category_fields": {"weighed": False}}

    [merchant] = merchants()
    assert invoice.merchant_id == merchant.id
    assert (merchant.name, merchant.normalised_name, merchant.country) == (
        "Example Mart",
        "example mart",
        "AE",
    )
    assert merchant.platform == "Amazon"


def test_type_extras_go_to_extras_and_a_valid_hsn_code_to_its_column(asha: User) -> None:
    data = extract_fixture("amazon_ae")
    data["extras"] = {"gstin": "29ABCDE1234F1Z5"}
    good, bad = data["line_items"]
    data["line_items"] = [
        {**good, "extras": {"hsn_code": "85444299", "igst": "4.76"}},
        {**bad, "extras": {"hsn_code": "not-a-code"}},
    ]
    invoice_id = save(asha.id, extracted(asha.id, data, triage_for("ecommerce", "IN")))

    [invoice] = invoices_of(asha.id, invoices_document(asha.id, invoice_id))
    assert invoice.extras["type_fields"] == {"gstin": "29ABCDE1234F1Z5"}
    assert invoice.country == "IN"
    first, second = lines_of(asha.id, invoice_id)
    assert first.hsn_code == "85444299"
    assert first.extras == {"type_fields": {"igst": "4.76"}}
    assert second.hsn_code is None
    assert second.extras == {"type_fields": {"hsn_code": "not-a-code"}}


def invoices_document(user_id: uuid.UUID, invoice_id: uuid.UUID) -> uuid.UUID:
    with user_session(user_id) as db:
        invoice = db.get(Invoice, invoice_id)
        assert invoice is not None
        return invoice.document_id


def test_the_country_comes_from_the_currency_when_triage_has_none(asha: User) -> None:
    data = {**extract_fixture("grocery_ae"), "currency": "INR"}
    invoice_id = save(asha.id, extracted(asha.id, data, triage_for(country=None)))
    [invoice] = invoices_of(asha.id, invoices_document(asha.id, invoice_id))
    assert invoice.country == "IN"


def test_an_invoice_without_a_merchant_name_has_no_merchant(asha: User) -> None:
    data = {**extract_fixture("grocery_ae"), "merchant": None}
    triage = {**triage_for(), "merchant_name": "  ...  "}
    invoice_id = save(asha.id, extracted(asha.id, data, triage))
    [invoice] = invoices_of(asha.id, invoices_document(asha.id, invoice_id))
    assert invoice.merchant_id is None
    assert merchants() == []


def test_the_triage_merchant_is_used_when_extraction_has_none(asha: User) -> None:
    data = {**extract_fixture("grocery_ae"), "merchant": None}
    save(asha.id, extracted(asha.id, data, {**triage_for(), "merchant_name": "Amazon.ae"}))
    assert [m.normalised_name for m in merchants()] == ["amazon ae"]


def test_an_invoice_with_no_lines_is_saved_with_none(asha: User) -> None:
    data = {**extract_fixture("grocery_ae"), "line_items": []}
    invoice_id = save(asha.id, extracted(asha.id, data))
    assert lines_of(asha.id, invoice_id) == []


# --- Idempotency ---


def test_saving_twice_leaves_one_invoice_with_its_lines(asha: User) -> None:
    document_id = extracted(asha.id)
    first = save(asha.id, document_id)
    line_ids = {line.id for line in lines_of(asha.id, first)}
    second = save(asha.id, document_id)

    assert first == second
    assert [i.id for i in invoices_of(asha.id, document_id)] == [first]
    lines = lines_of(asha.id, first)
    assert len(lines) == 2
    assert {line.id for line in lines}.isdisjoint(line_ids)  # replaced, not added to
    assert len(merchants()) == 1


def test_reprocessing_a_document_replaces_its_invoice(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, triage_for("grocery"))
    router = fake_extract(monkeypatch, "grocery_ae")
    document_id = upload(asha_client, receipt())
    [before] = invoices_of(asha.id, document_id)

    # Shorter answer this time: one line instead of two, another merchant.
    answer = extract_fixture("restaurant_ae")
    answer["line_items"] = answer["line_items"][:1]
    router.answers = [answer]
    with user_session(asha.id) as db:
        document = db.get(Document, document_id)
        assert document is not None
        extract_document(db, document)
        db.commit()

    [after] = invoices_of(asha.id, document_id)
    assert after.id == before.id
    assert after.grand_total == Decimal("173.25")
    assert after.raw_extraction == answer
    assert after.updated_at >= before.updated_at
    [line] = lines_of(asha.id, after.id)
    assert line.line_no == 1 and line.line_total == Decimal("95.00")
    assert [m.name for m in merchants()] == ["Example Mart", "Example Grill"]
    assert after.merchant_id == merchants()[1].id


def test_corrections_survive_reprocessing(asha: User) -> None:
    document_id = extracted(asha.id)
    invoice_id = save(asha.id, document_id)
    with user_session(asha.id) as db:
        db.add(
            Correction(
                user_id=asha.id,
                invoice_id=invoice_id,
                field_path="grand_total",
                old_value="21.00",
                new_value="22.00",
            )
        )
        db.commit()
    save(asha.id, document_id)
    with user_session(asha.id) as db:
        assert db.scalar(select(func.count()).select_from(Correction)) == 1


def test_a_new_reading_of_a_checked_invoice_needs_a_new_look(
    asha: User, asha_client: TestClient
) -> None:
    """Reviewed or corrected, then read again (merge, split, read again as): the values are the
    new reading's, so it is unreviewed and marked for review (S-36.6)."""
    document_id = extracted(asha.id)
    invoice_id = save(asha.id, document_id)
    assert asha_client.get(f"/documents/{document_id}").json()["corrected"] is False
    save(asha.id, document_id)
    with user_session(asha.id) as db:
        document = db.get(Document, document_id)
        assert document is not None and "review_reset" not in (document.extraction or {})
        invoice = db.get(Invoice, invoice_id)
        assert invoice is not None
        invoice.review_status = "reviewed"  # approved as is, no correction
        db.commit()

    save(asha.id, document_id)
    with user_session(asha.id) as db:
        invoice = db.get(Invoice, invoice_id)
        document = db.get(Document, document_id)
        assert invoice is not None and document is not None
        assert (invoice.review_status, invoice.reviewed_at) == ("unreviewed", None)
        assert (document.extraction or {})["review_reset"] is True
        db.add(
            Correction(
                user_id=asha.id,
                invoice_id=invoice_id,
                field_path="grand_total",
                old_value="21.00",
                new_value="22.00",
            )
        )
        db.commit()
    assert asha_client.get(f"/documents/{document_id}").json()["corrected"] is True


def test_deleting_the_document_deletes_its_invoice_and_lines(asha: User) -> None:
    document_id = extracted(asha.id)
    invoice_id = save(asha.id, document_id)
    with user_session(asha.id) as db:
        db.delete(db.get(Document, document_id))
        db.commit()
        assert db.scalar(select(func.count()).select_from(Invoice)) == 0
        assert db.scalar(select(func.count()).select_from(LineItem)) == 0
    assert lines_of(asha.id, invoice_id) == []
    assert len(merchants()) == 1  # merchants are global and stay


def test_a_document_without_an_extraction_is_refused(asha: User) -> None:
    document = make_document(asha.id, S.EXTRACTING)
    with user_session(asha.id) as db:
        row = db.get(Document, document.id)
        assert row is not None
        with pytest.raises(ValueError, match="no extraction"):
            save_invoice(db, row)


# --- Merchants ---


@pytest.mark.parametrize(
    ("printed", "normalised"),
    [
        ("Carrefour Hypermarket L.L.C.", "carrefour hypermarket"),
        ("CARREFOUR  HYPERMARKET", "carrefour hypermarket"),
        ("Lulu Hypermarket LLC", "lulu hypermarket"),
        ("Noon FZ-LLC", "noon"),
        ("Reliance Retail Pvt. Ltd.", "reliance retail"),
        ("Reliance Retail Private Limited", "reliance retail"),
        ("Marks & Spencer", "marks and spencer"),
        ("Amazon.ae", "amazon ae"),
        ("\uff21\uff2d\uff21\uff3a\uff2f\uff2e", "amazon"),  # full-width letters
        ("مطعم الريف", "مطعم الريف"),
        ("LLC", "llc"),  # a name that is only a company form is kept
        ("  ...  ", ""),
    ],
)
def test_merchant_names_are_normalised(printed: str, normalised: str) -> None:
    assert normalise_merchant_name(printed) == normalised


def test_the_same_merchant_is_found_across_documents_and_users(asha: User, db: Session) -> None:
    ravi = make_user(db, email="ravi@example.com", name="Ravi")
    for user_id, name in (
        (asha.id, "Carrefour Hypermarket L.L.C."),
        (asha.id, "CARREFOUR HYPERMARKET"),
        (ravi.id, "Carrefour hypermarket llc"),
    ):
        data = {**extract_fixture("grocery_ae"), "merchant": name}
        save(user_id, extracted(user_id, data))

    [merchant] = merchants()
    assert merchant.name == "Carrefour Hypermarket L.L.C."  # the first printed form


def test_the_same_name_in_another_country_is_another_merchant(asha: User) -> None:
    for country in ("AE", "IN", None, None):
        currency = {"AE": "AED", "IN": "INR"}.get(country or "", "USD")
        data = {**extract_fixture("grocery_ae"), "merchant": "Lulu", "currency": currency}
        save(asha.id, extracted(asha.id, data, triage_for(country=country)))
    assert sorted((m.country or "") for m in merchants()) == ["", "AE", "IN"]


# --- Isolation ---


def make_invoice(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    document = Document(
        user_id=user_id,
        source_channel="upload",
        original_filename="bill.jpg",
        mime="image/jpeg",
        size_bytes=1,
        sha256=uuid.uuid4().hex * 2,
    )
    db.add(document)
    db.flush()
    invoice = Invoice(user_id=user_id, document_id=document.id, grand_total=Decimal("10.00"))
    db.add(invoice)
    db.flush()
    return invoice.id


def make_line_item(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    line = LineItem(
        user_id=user_id,
        invoice_id=make_invoice(db, user_id),
        line_no=1,
        description_raw="Milk",
        line_total=Decimal("6.50"),
    )
    db.add(line)
    db.flush()
    return line.id


def make_correction(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    correction = Correction(
        user_id=user_id,
        invoice_id=make_invoice(db, user_id),
        field_path="grand_total",
        old_value="10.00",
        new_value="11.00",
    )
    db.add(correction)
    db.flush()
    return correction.id


def test_invoices_are_isolated(clean_state: None) -> None:
    assert_isolated("invoices", make_invoice)


def test_line_items_are_isolated(clean_state: None) -> None:
    assert_isolated("line_items", make_line_item)


def test_corrections_are_isolated(clean_state: None) -> None:
    assert_isolated("corrections", make_correction)

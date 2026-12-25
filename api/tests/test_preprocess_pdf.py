"""PDF preprocessing: page images, text layer, digital or scanned, passwords, page limit (S-5.3).

Fixtures are generated here rather than committed: a digital invoice with real text on every page,
a scanned one (each page only a picture), and password-protected ones.
"""

import io
import uuid
from collections.abc import Iterator
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.models import Document, DocumentPage, DocumentStatus, User
from app.pipeline.preprocess import (
    DIGITAL,
    PASSWORD_PROTECTED,
    PDF_TOO_LONG,
    PDF_UNREADABLE,
    REASONS,
    SCANNED,
    PdfLocked,
    PdfRejected,
    prepare_pdf,
    preprocess_document,
)
from app.storage import get_storage
from tests.conftest import TEST_STORAGE_PATH
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import events_of, status_of, upload

A4 = (595, 842)  # points
AES_256: int = pymupdf.PDF_ENCRYPT_AES_256  # type: ignore[attr-defined]  # set at import time
LIMITS: dict[str, Any] = {
    "dpi": 200,
    "max_pages": 30,
    "max_pixels": 100_000_000,
    "text_min_chars": 20,
    "jpeg_quality": 90,
}

INVOICE_LINES = [
    ["Amazon.ae", "Tax Invoice", "Order number 171-1234567-7654321", "Sold by: Amazon.ae"],
    ["Item: USB-C cable 2m", "Qty 1   AED 39.00", "VAT 5%   AED 1.95", "Total AED 40.95"],
]


# --- Fixtures ---


def _save(pdf: pymupdf.Document, **options: object) -> bytes:
    out = io.BytesIO()
    pdf.save(out, **options)
    pdf.close()
    return out.getvalue()


def digital_pdf(pages: list[list[str]] = INVOICE_LINES) -> bytes:
    """A PDF whose pages carry real text, like an invoice downloaded from Amazon."""
    pdf = pymupdf.open()
    for lines in pages:
        page = pdf.new_page(width=A4[0], height=A4[1])
        for n, line in enumerate(lines):
            page.insert_text((72, 100 + 24 * n), line, fontsize=14)
    return _save(pdf)


def scan_image() -> bytes:
    """A grey 'photo' of a page, with a dark block standing in for printed text."""
    image = Image.new("RGB", (600, 850), (235, 235, 230))
    image.paste((40, 40, 40), (60, 80, 540, 120))
    out = io.BytesIO()
    image.save(out, "JPEG")
    return out.getvalue()


def scanned_pdf(pages: int = 2) -> bytes:
    """A PDF from a scanner: every page is only a picture, with no text layer."""
    pdf = pymupdf.open()
    for _ in range(pages):
        page = pdf.new_page(width=A4[0], height=A4[1])
        page.insert_image(page.rect, stream=scan_image())
    return _save(pdf)


def mixed_pdf() -> bytes:
    """Page 1 digital, page 2 a scanned attachment."""
    pdf = pymupdf.open(stream=digital_pdf(INVOICE_LINES[:1]), filetype="pdf")
    page = pdf.new_page(width=A4[0], height=A4[1])
    page.insert_image(page.rect, stream=scan_image())
    return _save(pdf)


def encrypted_pdf(user_pw: str = "4321") -> bytes:
    """A statement-style PDF that needs a password to open (or, with `user_pw=""`, only to
    change it: it opens without one)."""
    pdf = pymupdf.open(stream=digital_pdf(), filetype="pdf")
    return _save(pdf, encryption=AES_256, user_pw=user_pw, owner_pw="owner-secret")


def blank_pdf(pages: int, size: tuple[float, float] = A4) -> bytes:
    pdf = pymupdf.open()
    for _ in range(pages):
        pdf.new_page(width=size[0], height=size[1])
    return _save(pdf)


def image_of(data: bytes) -> Image.Image:
    return Image.open(io.BytesIO(data))


# --- prepare_pdf ---


def test_a_digital_pdf_has_text_for_every_page() -> None:
    pages = prepare_pdf(digital_pdf(), **LIMITS)
    assert len(pages) == 2
    assert [p.pdf_kind for p in pages] == [DIGITAL, DIGITAL]
    assert pages[0].text is not None and "Order number 171-1234567-7654321" in pages[0].text
    assert pages[1].text is not None and "Total AED 40.95" in pages[1].text
    assert pages[0].text.index("Amazon.ae") < pages[0].text.index("Tax Invoice")  # reading order


def test_pages_are_rendered_at_about_200_dpi_and_digital_ones_stay_png() -> None:
    [page] = prepare_pdf(digital_pdf(INVOICE_LINES[:1]), **LIMITS)
    assert (page.width, page.height) == (1653, 2339)  # A4 at 200 DPI
    assert page.mime == "image/png"
    image = image_of(page.data)
    assert image.format == "PNG"
    assert image.size == (page.width, page.height)
    assert image.mode == "RGB"


def test_a_scanned_pdf_is_marked_scanned_and_saved_as_jpeg() -> None:
    pages = prepare_pdf(scanned_pdf(), **LIMITS)
    assert [p.pdf_kind for p in pages] == [SCANNED, SCANNED]
    assert [p.text for p in pages] == [None, None]
    assert all(p.mime == "image/jpeg" for p in pages)
    assert image_of(pages[0].data).format == "JPEG"


def test_each_page_is_marked_on_its_own() -> None:
    pages = prepare_pdf(mixed_pdf(), **LIMITS)
    assert [p.pdf_kind for p in pages] == [DIGITAL, SCANNED]


def test_a_page_with_only_a_few_characters_counts_as_scanned() -> None:
    # A scan with a stamped page number has a text layer, but not one to rely on.
    pages = prepare_pdf(digital_pdf([["Page 1 of 1"]]), **LIMITS)
    assert pages[0].pdf_kind == SCANNED
    assert pages[0].text == "Page 1 of 1"  # still kept


def test_the_text_threshold_is_a_setting() -> None:
    pages = prepare_pdf(digital_pdf([["Page 1 of 1"]]), **{**LIMITS, "text_min_chars": 5})
    assert pages[0].pdf_kind == DIGITAL


def test_the_dpi_is_a_setting() -> None:
    [page] = prepare_pdf(blank_pdf(1), **{**LIMITS, "dpi": 72})
    assert (page.width, page.height) == A4


def test_a_password_protected_pdf_is_locked() -> None:
    with pytest.raises(PdfLocked):
        prepare_pdf(encrypted_pdf(), **LIMITS)


def test_a_pdf_with_only_an_owner_password_opens() -> None:
    pages = prepare_pdf(encrypted_pdf(user_pw=""), **LIMITS)
    assert [p.pdf_kind for p in pages] == [DIGITAL, DIGITAL]


def test_too_many_pages_are_refused() -> None:
    with pytest.raises(PdfRejected) as refused:
        prepare_pdf(blank_pdf(31), **LIMITS)
    assert refused.value.code == PDF_TOO_LONG
    assert len(prepare_pdf(blank_pdf(30), **{**LIMITS, "dpi": 10})) == 30


def test_a_200_page_statement_passes_and_201_pages_dont() -> None:
    """The limit preprocessing applies is the statement one (S-34.7)."""
    limits = {**LIMITS, "dpi": 10, "max_pages": 200}
    assert len(prepare_pdf(blank_pdf(200), **limits)) == 200
    with pytest.raises(PdfRejected) as refused:
        prepare_pdf(blank_pdf(201), **limits)
    assert refused.value.code == PDF_TOO_LONG


def test_the_page_limit_is_a_setting() -> None:
    with pytest.raises(PdfRejected):
        prepare_pdf(blank_pdf(3), **{**LIMITS, "max_pages": 2})


def test_a_huge_page_is_rendered_within_the_pixel_limit() -> None:
    # 200 x 200 inches: 40000 x 40000 pixels at 200 DPI.
    [page] = prepare_pdf(blank_pdf(1, (14_400, 14_400)), **{**LIMITS, "max_pixels": 4_000_000})
    assert page.width * page.height <= 4_000_000
    assert page.width == page.height


@pytest.mark.parametrize(
    "data",
    [
        b"%PDF-1.7\n" + uuid.uuid4().bytes * 16,  # a header and noise
        b"%PDF-1.4\n%%EOF\n",  # no pages
    ],
)
def test_an_unreadable_pdf_is_refused(data: bytes) -> None:
    with pytest.raises(PdfRejected) as refused:
        prepare_pdf(data, **LIMITS)
    assert refused.value.code == PDF_UNREADABLE


# --- The preprocess stage ---


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def pages_of(user_id: uuid.UUID, document_id: uuid.UUID) -> list[DocumentPage]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(DocumentPage)
                .where(DocumentPage.document_id == document_id)
                .order_by(DocumentPage.page_no)
            )
        )


def stored_files() -> set[str]:
    return {
        str(p.relative_to(TEST_STORAGE_PATH)) for p in TEST_STORAGE_PATH.rglob("*") if p.is_file()
    }


def test_an_uploaded_digital_pdf_gets_a_page_image_and_text_per_page(
    asha: User, asha_client: TestClient
) -> None:
    document_id = upload(asha_client, digital_pdf(), "amazon-invoice.pdf")
    assert status_of(asha.id, document_id) == DocumentStatus.PROCESSED

    rows = pages_of(asha.id, document_id)
    prefix = f"{asha.id}/{document_id}"
    assert [(r.page_no, r.file_key, r.source_key, r.mime, r.pdf_kind) for r in rows] == [
        (1, f"{prefix}/pages/001.png", f"{prefix}/original.pdf", "image/png", DIGITAL),
        (2, f"{prefix}/pages/002.png", f"{prefix}/original.pdf", "image/png", DIGITAL),
    ]
    assert all(r.text for r in rows)
    assert rows[1].text is not None and "Total AED 40.95" in rows[1].text
    assert stored_files() == {f"{prefix}/original.pdf", rows[0].file_key, rows[1].file_key}

    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["mime"] == "application/pdf"
    assert detail["page_count"] == 2
    assert [(p["page_no"], p["mime"], p["pdf_kind"]) for p in detail["pages"]] == [
        (1, "image/png", DIGITAL),
        (2, "image/png", DIGITAL),
    ]
    assert "text" not in detail["pages"][0]  # document content stays out of the list API
    page = asha_client.get(f"/documents/{document_id}/pages/2")
    assert page.headers["content-type"] == "image/png"
    assert asha_client.get(f"/documents/{document_id}/file").content.startswith(b"%PDF-")


def test_an_uploaded_scanned_pdf_is_marked_scanned(asha: User, asha_client: TestClient) -> None:
    document_id = upload(asha_client, scanned_pdf(), "scan.pdf")
    assert status_of(asha.id, document_id) == DocumentStatus.PROCESSED
    rows = pages_of(asha.id, document_id)
    assert [(r.pdf_kind, r.mime, r.text) for r in rows] == [
        (SCANNED, "image/jpeg", None),
        (SCANNED, "image/jpeg", None),
    ]


def test_a_protected_pdf_stops_at_password_needed(asha: User, asha_client: TestClient) -> None:
    document_id = upload(asha_client, encrypted_pdf(), "statement.pdf")
    assert status_of(asha.id, document_id) == DocumentStatus.PASSWORD_NEEDED

    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["rejection_reason"] == PASSWORD_PROTECTED
    assert detail["pages"] == []
    last = events_of(asha.id, document_id)[-1]
    assert (last.from_status, last.to_status) == ("preprocessing", "password_needed")
    assert last.details == {"stage": "preprocess", "reason": "password_protected"}
    assert stored_files() == {f"{asha.id}/{document_id}/original.pdf"}  # kept as uploaded


def test_a_pdf_over_the_statement_page_limit_fails_with_a_reason(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    """A PDF may be as long as a statement may be (S-34.7); triage refuses a long invoice
    (tests/test_triage.py)."""
    monkeypatch.setenv("STATEMENT_MAX_PAGES", "3")
    get_settings.cache_clear()
    try:
        document_id = upload(asha_client, blank_pdf(4), "long.pdf")
    finally:
        monkeypatch.delenv("STATEMENT_MAX_PAGES")
        get_settings.cache_clear()
    assert status_of(asha.id, document_id) == DocumentStatus.FAILED
    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["rejection_reason"] == REASONS[PDF_TOO_LONG]
    assert detail["rejection_reason"] == (
        "PDF has too many pages even for a statement - upload it in parts"
    )
    last = events_of(asha.id, document_id)[-1]
    assert last.details == {"stage": "preprocess", "error": "PdfRejected", "reason": PDF_TOO_LONG}
    assert pages_of(asha.id, document_id) == []


def test_running_the_stage_again_on_a_pdf_creates_no_extra_pages_or_files(
    asha: User, asha_client: TestClient
) -> None:
    document_id = upload(asha_client, mixed_pdf(), "invoice.pdf")
    before = [(r.page_no, r.file_key, r.pdf_kind, r.text) for r in pages_of(asha.id, document_id)]
    files_before = stored_files()
    page_before = get_storage().open(before[1][1]).read()

    with user_session(asha.id) as db:
        document = db.scalars(select(Document).where(Document.id == document_id)).one()
        preprocess_document(db, document)
        preprocess_document(db, document)
        db.commit()
        assert document.page_count == 2

    after = [(r.page_no, r.file_key, r.pdf_kind, r.text) for r in pages_of(asha.id, document_id)]
    assert after == before
    assert stored_files() == files_before
    assert get_storage().open(after[1][1]).read() == page_before

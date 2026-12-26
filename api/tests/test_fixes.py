"""Fixing a stopped document: replace file, retake page, process anyway (S-6.3).

The pipeline runs inline; triage answers from recorded fixtures, extraction and validation are
still stubs, so a document that passes triage ends `processed`.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents import fixes
from app.documents.fixes import (
    ALREADY_UPLOADED,
    NOT_A_BILL_ONLY,
    NOT_REPLACEABLE,
    ONE_FILE,
    PAGE_MUST_BE_PHOTO,
    SAME_FILE,
    TRY_AGAIN_ONLY,
)
from app.models import Document, DocumentPage, DocumentStatus, User
from app.pipeline.preprocess import PASSWORD_PROTECTED
from app.storage import get_storage
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    FULL_PATH,
    events_of,
    fake_triage,
    path_of,
    receipt,
    skip_quality_gate,
    status_of,
    upload,
)
from tests.test_preprocess_pdf import digital_pdf, encrypted_pdf

S = DocumentStatus

SHARP = receipt()
BLURRED = receipt(blur=6)


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


@pytest.fixture
def ben_client(ben: User) -> Iterator[TestClient]:
    with signed_in(ben.email) as c:
        yield c


def document_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        return db.scalars(select(Document).where(Document.id == document_id)).one()


def pages_of(user_id: uuid.UUID, document_id: uuid.UUID) -> list[DocumentPage]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(DocumentPage)
                .where(DocumentPage.document_id == document_id)
                .order_by(DocumentPage.page_no)
            )
        )


def replace(client: TestClient, document_id: uuid.UUID, data: bytes, name: str = "new.jpg") -> Any:
    return client.post(
        f"/documents/{document_id}/replace",
        files={"file": (name, data, "application/octet-stream")},
    )


def retake(client: TestClient, document_id: uuid.UUID, page_no: int, data: bytes) -> Any:
    return client.post(
        f"/documents/{document_id}/pages/{page_no}/replace",
        files={"file": ("retake.jpg", data, "application/octet-stream")},
    )


def combined(client: TestClient, *images: bytes) -> uuid.UUID:
    files = [("files", (f"p{i}.jpg", data, "image/jpeg")) for i, data in enumerate(images, 1)]
    response = client.post("/documents", files=files, data={"combine": "true"})
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["results"][0]["document_id"])


def exists(key: str) -> bool:
    return get_storage().exists(key)


# --- Replace file ---


def test_replacing_a_blurry_photo_with_a_sharp_one_finishes_on_the_same_document(
    asha: User, asha_client: TestClient
) -> None:
    document_id = upload(asha_client, BLURRED, "blurry.jpg")
    before = document_of(asha.id, document_id)
    assert before.status == S.UNCLEAR_IMAGE
    assert before.rejection_reason == "Too blurry — hold steady and retake"
    old_key = before.original_key
    assert old_key is not None and exists(old_key)

    response = replace(asha_client, document_id, SHARP, "sharp.jpg")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == str(document_id)
    assert body["status"] == S.PROCESSED
    assert body["original_filename"] == "sharp.jpg"
    assert body["rejection_reason"] is None
    assert body["failed_pages"] == []
    after = document_of(asha.id, document_id)
    assert after.quality is not None and after.quality["grade"] == "pass"
    assert after.doc_kind == "tax_invoice"
    assert after.page_count == 1 and after.original_key != old_key
    assert not exists(old_key)
    assert after.original_key is not None and exists(after.original_key)
    # The first run stopped at quality; the second runs the whole way from queued.
    assert path_of(asha.id, document_id) == [
        *FULL_PATH[:3],
        ("quality", "unclear_image"),
        ("unclear_image", "queued"),
        *FULL_PATH[1:],
    ]
    replaced = [e for e in events_of(asha.id, document_id) if e.from_status == "unclear_image"]
    assert replaced[0].details == {"action": "replace_file"}
    with user_session(asha.id) as db:
        ids = list(db.scalars(select(Document.id).where(Document.user_id == asha.id)))
    assert ids == [document_id]  # no second document was made


def test_the_same_file_again_is_refused(asha: User, asha_client: TestClient) -> None:
    document_id = upload(asha_client, BLURRED)
    response = replace(asha_client, document_id, BLURRED)
    assert response.status_code == 409
    assert response.json()["detail"] == SAME_FILE
    assert status_of(asha.id, document_id) == S.UNCLEAR_IMAGE


def test_a_file_already_uploaded_as_another_document_is_refused(
    asha: User, asha_client: TestClient
) -> None:
    upload(asha_client, SHARP)
    document_id = upload(asha_client, BLURRED)
    response = replace(asha_client, document_id, SHARP)
    assert response.status_code == 409
    assert response.json()["detail"] == ALREADY_UPLOADED
    assert status_of(asha.id, document_id) == S.UNCLEAR_IMAGE
    # The refused file isn't left in storage.
    prefix = f"{asha.id}/{document_id}/replaced"
    folder = get_storage()._path(prefix)  # type: ignore[attr-defined]
    assert not folder.exists() or not any(folder.iterdir())


def test_a_processed_document_cant_be_replaced(asha: User, asha_client: TestClient) -> None:
    document_id = upload(asha_client, SHARP)
    assert status_of(asha.id, document_id) == S.PROCESSED
    response = replace(asha_client, document_id, receipt(size=(1000, 1300)))
    assert response.status_code == 409
    assert response.json()["detail"] == NOT_REPLACEABLE


def test_an_unsupported_or_too_large_file_is_refused(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id = upload(asha_client, BLURRED)
    assert replace(asha_client, document_id, b"PK\x03\x04 a docx").status_code == 422
    monkeypatch.setattr(fixes, "MAX_FILE_BYTES", 1000)
    response = replace(asha_client, document_id, SHARP)
    assert response.status_code == 422
    assert response.json()["detail"] == "Larger than 25 MB."
    assert status_of(asha.id, document_id) == S.UNCLEAR_IMAGE


def test_a_locked_pdf_can_be_replaced_by_an_unlocked_one(
    asha: User, asha_client: TestClient
) -> None:
    files = [("files", ("statement.pdf", encrypted_pdf(), "application/pdf"))]
    document_id = uuid.UUID(
        asha_client.post("/documents", files=files).json()["results"][0]["document_id"]
    )
    assert document_of(asha.id, document_id).rejection_reason == PASSWORD_PROTECTED

    response = replace(asha_client, document_id, digital_pdf(), "bill.pdf")

    assert response.status_code == 200, response.text
    after = document_of(asha.id, document_id)
    assert after.status == S.PROCESSED
    assert after.mime == "application/pdf"
    pages = pages_of(asha.id, document_id)
    assert pages and all(p.pdf_kind == "digital" for p in pages)


def test_a_combined_document_replaced_by_one_file_becomes_a_single_file(
    asha: User, asha_client: TestClient
) -> None:
    document_id = combined(asha_client, SHARP, BLURRED)
    old_sources = {p.source_key for p in pages_of(asha.id, document_id)}
    response = replace(asha_client, document_id, receipt(size=(1000, 1300)))
    assert response.status_code == 200, response.text
    after = document_of(asha.id, document_id)
    assert after.status == S.PROCESSED and after.original_key is not None
    assert [p.source_key for p in pages_of(asha.id, document_id)] == [after.original_key]
    assert not any(exists(key) for key in old_sources)


# --- Process anyway ---


def test_a_bill_marked_not_a_bill_can_be_processed_anyway(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_triage(monkeypatch, "menu")
    document_id = upload(asha_client, SHARP)
    assert status_of(asha.id, document_id) == S.NOT_A_BILL

    response = asha_client.post(f"/documents/{document_id}/process-anyway")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == S.PROCESSED
    after = document_of(asha.id, document_id)
    assert after.triage is not None and after.triage["user_says_bill"] is True
    assert after.triage["doc_kind"] == "not_a_bill"  # the model's answer stays on record
    assert after.doc_kind is None and after.rejection_reason is None
    path = path_of(asha.id, document_id)
    assert path[path.index(("triage", "not_a_bill")) :] == [
        ("triage", "not_a_bill"),
        ("not_a_bill", "triage"),
        ("triage", "extracting"),
        ("extracting", "validating"),
        ("validating", "processed"),
    ]


def test_only_a_not_a_bill_document_can_be_processed_anyway(
    asha: User, asha_client: TestClient
) -> None:
    document_id = upload(asha_client, BLURRED)
    response = asha_client.post(f"/documents/{document_id}/process-anyway")
    assert response.status_code == 409
    assert response.json()["detail"] == NOT_A_BILL_ONLY
    assert status_of(asha.id, document_id) == S.UNCLEAR_IMAGE


def test_an_unclear_document_can_be_tried_again_with_its_own_file(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # S-34.14: after the checks are fixed, a stopped document runs again from the same file.
    document_id = upload(asha_client, BLURRED, "blurry.jpg")
    before = document_of(asha.id, document_id)
    assert before.status == S.UNCLEAR_IMAGE
    skip_quality_gate(monkeypatch)  # stands in for the fixed checks

    response = asha_client.post(f"/documents/{document_id}/try-again")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == S.PROCESSED
    after = document_of(asha.id, document_id)
    assert after.original_key == before.original_key
    assert after.rejection_reason is None
    assert any(
        (e.details or {}).get("action") == "try_again" for e in events_of(asha.id, document_id)
    )


def test_only_a_stopped_document_can_be_tried_again(
    asha: User, asha_client: TestClient, ben_client: TestClient
) -> None:
    done = upload(asha_client, SHARP)
    assert status_of(asha.id, done) == S.PROCESSED
    response = asha_client.post(f"/documents/{done}/try-again")
    assert response.status_code == 409
    assert response.json()["detail"] == TRY_AGAIN_ONLY

    blurry = upload(asha_client, BLURRED)
    assert ben_client.post(f"/documents/{blurry}/try-again").status_code == 404
    assert status_of(asha.id, blurry) == S.UNCLEAR_IMAGE


def test_a_not_a_bill_document_can_also_be_replaced(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_triage(monkeypatch, "selfie")
    document_id = upload(asha_client, SHARP)
    assert status_of(asha.id, document_id) == S.NOT_A_BILL
    fake_triage(monkeypatch, "amazon_invoice")
    response = replace(asha_client, document_id, receipt(size=(1000, 1300)))
    assert response.status_code == 200, response.text
    assert response.json()["status"] == S.PROCESSED
    assert document_of(asha.id, document_id).triage["merchant_name"]  # type: ignore[index]


# --- Retake page N ---


def test_retaking_the_blurry_page_of_a_combined_document(
    asha: User, asha_client: TestClient
) -> None:
    document_id = combined(asha_client, SHARP, BLURRED, receipt(size=(1000, 1300)))
    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["status"] == S.UNCLEAR_IMAGE
    assert detail["failed_pages"] == [2]
    assert detail["rejection_reason"] == "Too blurry — hold steady and retake (page 2)"
    before = pages_of(asha.id, document_id)
    sha_before = document_of(asha.id, document_id).sha256

    response = retake(asha_client, document_id, 2, receipt(size=(950, 1250)))

    assert response.status_code == 200, response.text
    assert response.json()["status"] == S.PROCESSED
    assert response.json()["failed_pages"] == []
    after = pages_of(asha.id, document_id)
    assert len(after) == 3
    assert after[0].source_key == before[0].source_key
    assert after[2].source_key == before[2].source_key
    assert after[1].source_key != before[1].source_key
    assert "/replaced/" in after[1].source_key
    assert not exists(before[1].source_key)
    document = document_of(asha.id, document_id)
    assert document.sha256 != sha_before
    assert document.original_key is None
    replaced = [e for e in events_of(asha.id, document_id) if e.from_status == "unclear_image"]
    assert replaced[0].details == {"action": "replace_page", "page_no": 2}


def test_retake_needs_a_combined_document_a_photo_and_a_real_page(
    asha: User, asha_client: TestClient
) -> None:
    single = upload(asha_client, BLURRED)
    response = retake(asha_client, single, 1, SHARP)
    assert response.status_code == 409
    assert response.json()["detail"] == ONE_FILE

    document_id = combined(asha_client, SHARP, receipt(size=(800, 1100), blur=6))
    response = retake(asha_client, document_id, 2, digital_pdf())
    assert response.status_code == 422
    assert response.json()["detail"] == PAGE_MUST_BE_PHOTO
    assert retake(asha_client, document_id, 9, SHARP).status_code == 404
    assert status_of(asha.id, document_id) == S.UNCLEAR_IMAGE


# --- Isolation ---


def test_another_user_cant_fix_my_document(
    asha: User, asha_client: TestClient, ben_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    blurry = upload(asha_client, BLURRED)
    pages = combined(asha_client, receipt(size=(800, 1100)), receipt(size=(850, 1150), blur=6))
    fake_triage(monkeypatch, "selfie")
    selfie = upload(asha_client, SHARP)

    assert replace(ben_client, blurry, receipt(size=(1000, 1300))).status_code == 404
    assert retake(ben_client, pages, 2, receipt(size=(1000, 1300))).status_code == 404
    assert ben_client.post(f"/documents/{selfie}/process-anyway").status_code == 404
    assert status_of(asha.id, blurry) == S.UNCLEAR_IMAGE
    assert status_of(asha.id, pages) == S.UNCLEAR_IMAGE
    assert status_of(asha.id, selfie) == S.NOT_A_BILL

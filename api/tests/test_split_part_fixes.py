"""Fixing one part of a split upload changes only that part (S-36.1).

Parts cut from an upload (S-34.11) and receipts cropped from a photo (S-34.12) point at the
original's files as their pages' sources. Replacing a part's file or page must never delete those,
a part given a file of its own is read from it, and trying a crop again keeps the crop.

The pipeline runs inline; triage answers from recorded fixtures.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents import fixes
from app.documents.receipt_photos import receipts_photo
from app.documents.splitting import parts_of
from app.models import Document, DocumentPage, DocumentStatus, User
from app.storage import get_storage
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    fake_triage,
    receipt,
    skip_quality_gate,
    triage_fixture,
    upload,
)
from tests.test_preprocess_pdf import digital_pdf

S = DocumentStatus

ONE = triage_fixture("amazon_invoice")
SELFIE = triage_fixture("selfie")


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


@pytest.fixture(autouse=True)
def _pages_pass_quality(monkeypatch: pytest.MonkeyPatch) -> None:
    skip_quality_gate(monkeypatch)


def two_bills(source_kind: str) -> dict[str, Any]:
    """Triage's answer for an upload of two one-page bills."""
    return {
        **ONE,
        "source_kind": source_kind,
        "receipts_in_image": 2,
        "bills": [{"first_page": 1, "last_page": 1}, {"first_page": 2, "last_page": 2}],
        "receipts_per_page": [1, 1],
    }


def two_receipts() -> dict[str, Any]:
    """Triage's answer for one photo holding two receipts."""
    return {
        **triage_fixture("two_receipts"),
        "receipts_in_image": 2,
        "bills": [{"first_page": 1, "last_page": 1}] * 2,
        "receipts_per_page": [2],
        "receipt_boxes": [],
    }


def document(user_id: uuid.UUID, document_id: uuid.UUID | str) -> Document:
    with user_session(user_id) as db:
        return db.scalars(select(Document).where(Document.id == uuid.UUID(str(document_id)))).one()


def parts(user_id: uuid.UUID, original_id: uuid.UUID | str) -> list[Document]:
    with user_session(user_id) as db:
        return parts_of(db, uuid.UUID(str(original_id)))


def pages_of(user_id: uuid.UUID, document_id: uuid.UUID) -> list[DocumentPage]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(DocumentPage)
                .where(DocumentPage.document_id == document_id)
                .order_by(DocumentPage.page_no)
            )
        )


def keys_of(user_id: uuid.UUID, document_id: uuid.UUID) -> set[str]:
    return {
        key for page in pages_of(user_id, document_id) for key in (page.file_key, page.source_key)
    }


def all_exist(keys: set[str]) -> bool:
    storage = get_storage()
    return all(storage.exists(key) for key in keys)


def set_status(user_id: uuid.UUID, document_id: uuid.UUID, status: DocumentStatus) -> None:
    with user_session(user_id) as db:
        db.execute(update(Document).where(Document.id == document_id).values(status=status))
        db.commit()


def own(user_id: uuid.UUID, document_id: uuid.UUID) -> str:
    return f"{user_id}/{document_id}/"


def test_replacing_the_file_of_a_pdf_part_keeps_the_original_and_reads_the_new_file(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    # Both parts are "not a bill", so they can be fixed.
    fake_triage(monkeypatch, [two_bills("digital_pdf"), SELFIE, SELFIE])
    order = digital_pdf([["Tax invoice one", "FIRST-END"], ["Tax invoice two", "SECOND-END"]])
    response = asha_client.post(
        "/documents", files=[("files", ("order.pdf", order, "application/pdf"))]
    )
    assert response.status_code == 201, response.text
    original_id = response.json()["results"][0]["document_id"]
    original = document(asha.id, original_id)
    first, second = parts(asha.id, original_id)
    assert first.status == second.status == S.NOT_A_BILL
    assert original.original_key is not None
    kept = {original.original_key} | keys_of(asha.id, original.id) | keys_of(asha.id, second.id)

    fake_triage(monkeypatch, {**ONE, "source_kind": "digital_pdf"})
    new = digital_pdf([["Tax invoice replaced", "REPLACED-END"]])
    response = asha_client.post(
        f"/documents/{first.id}/replace",
        files={"file": ("new.pdf", new, "application/octet-stream")},
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == S.PROCESSED
    assert all_exist(kept)  # the original's file, and every file of the other part
    after = document(asha.id, first.id)
    assert after.original_key is not None and after.original_key.startswith(own(asha.id, first.id))
    [page] = pages_of(asha.id, first.id)  # read from the new file, not left with no pages
    assert page.source_key == after.original_key
    assert "REPLACED-END" in (page.text or "")
    assert document(asha.id, second.id).status == S.NOT_A_BILL


def test_retaking_a_page_of_a_photo_part_keeps_the_original_photos(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, [two_bills("photo"), SELFIE, SELFIE])
    files = [
        ("files", ("page-1.jpg", receipt(), "image/jpeg")),
        ("files", ("page-2.jpg", receipt(size=(950, 1250)), "image/jpeg")),
    ]
    response = asha_client.post("/documents", files=files, data={"combine": "true"})
    assert response.status_code == 201, response.text
    original_id = uuid.UUID(response.json()["results"][0]["document_id"])
    first, second = parts(asha.id, original_id)
    assert first.status == second.status == S.NOT_A_BILL
    kept = keys_of(asha.id, original_id) | keys_of(asha.id, second.id)

    fake_triage(monkeypatch, ONE)
    response = asha_client.post(
        f"/documents/{first.id}/pages/1/replace",
        files={"file": ("retake.jpg", receipt(size=(900, 1200)), "application/octet-stream")},
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == S.PROCESSED
    assert all_exist(kept)
    [page] = pages_of(asha.id, first.id)
    assert page.source_key.startswith(own(asha.id, first.id) + "replaced/")
    assert page.file_key.startswith(own(asha.id, first.id))


def test_trying_a_cropped_receipt_again_keeps_the_crop(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, [two_receipts(), ONE])
    original_id = upload(asha_client, receipts_photo(2), name="table.jpg")
    crop = parts(asha.id, original_id)[0]
    [before] = pages_of(asha.id, crop.id)
    [photo] = pages_of(asha.id, uuid.UUID(str(original_id)))
    assert (before.width, before.height) != (photo.width, photo.height)
    set_status(asha.id, crop.id, S.FAILED)  # stands in for a crop that stopped

    response = asha_client.post(f"/documents/{crop.id}/try-again")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == S.PROCESSED
    [after] = pages_of(asha.id, crop.id)  # still the crop, not the whole photo
    assert (after.width, after.height) == (before.width, before.height)
    assert after.file_key == before.file_key
    assert all_exist({after.file_key, after.source_key})


def test_only_a_documents_own_files_are_deleted_when_it_is_fixed() -> None:
    user_id, document_id, other_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    document = Document(id=document_id, user_id=user_id)
    mine = f"{user_id}/{document_id}/pages/001.jpg"
    original = f"{user_id}/{other_id}/original.pdf"  # the original's, or a merged document's
    lookalike = f"{user_id}/{document_id}x/original.pdf"
    assert fixes._own_files(document, [mine, original, lookalike]) == {mine}

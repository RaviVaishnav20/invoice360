"""Splitting an upload that holds several invoices on separate pages (S-34.11).

Triage answers come from recorded fixtures with page ranges added; no test calls an AI service.
"""

import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents import merging
from app.documents.splitting import part_id, part_ranges, parts_of
from app.models import Document, DocumentPage, DocumentStatus, Invoice, MergeSignal, User
from app.pipeline import tasks
from app.pipeline.triage import (
    SEVERAL_RECEIPTS,
    SEVERAL_RECEIPTS_ON_PAGE,
    split_ranges,
    triage_document,
)
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    FULL_PATH,
    extract_fixture,
    fake_extract,
    fake_triage,
    path_of,
    receipt,
    skip_quality_gate,
    triage_fixture,
    upload,
)
from tests.test_preprocess_pdf import digital_pdf

S = DocumentStatus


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


def pdf(pages: int) -> bytes:
    return digital_pdf(
        [[f"Tax invoice on page {n}", f"TEXT-OF-PAGE-{n}-END"] for n in range(1, pages + 1)]
    )


def upload_pdf(client: TestClient, data: bytes, name: str = "order.pdf") -> dict[str, Any]:
    response = client.post("/documents", files=[("files", (name, data, "application/pdf"))])
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()["results"][0]
    return result


def answer(bills: list[tuple[int, int]], pages: int, receipts: int | None = None) -> dict[str, Any]:
    """The invoice fixture, with `bills` as the page ranges triage gave."""
    per_page = [sum(1 for first, _ in bills if first == n) for n in range(1, pages + 1)]
    return {
        **triage_fixture("amazon_invoice"),
        "source_kind": "digital_pdf",
        "receipts_in_image": len(bills) if receipts is None else receipts,
        "bills": [{"first_page": first, "last_page": last} for first, last in bills],
        "receipts_per_page": per_page,
    }


ONE_PAGE = answer([(1, 1)], 1)


def documents(user_id: uuid.UUID) -> list[Document]:
    with user_session(user_id) as db:
        return list(db.scalars(select(Document).order_by(Document.seq)))


def document(user_id: uuid.UUID, document_id: uuid.UUID | str) -> Document:
    with user_session(user_id) as db:
        return db.scalars(select(Document).where(Document.id == uuid.UUID(str(document_id)))).one()


def parts(user_id: uuid.UUID, original_id: uuid.UUID | str) -> list[Document]:
    with user_session(user_id) as db:
        return parts_of(db, uuid.UUID(str(original_id)))


def page_texts(user_id: uuid.UUID, document_id: uuid.UUID) -> list[str]:
    with user_session(user_id) as db:
        pages = db.scalars(
            select(DocumentPage)
            .where(DocumentPage.document_id == document_id)
            .order_by(DocumentPage.page_no)
        )
        return [p.text or "" for p in pages]


def invoices(user_id: uuid.UUID) -> list[Invoice]:
    with user_session(user_id) as db:
        return list(db.scalars(select(Invoice)))


# --- The split rule ---


@pytest.mark.parametrize(
    ("bills", "pages", "expected"),
    [
        ([(1, 1), (2, 2), (3, 3), (4, 4)], 4, [(1, 1), (2, 2), (3, 3), (4, 4)]),
        ([(1, 2), (3, 3), (4, 6)], 6, [(1, 2), (3, 3), (4, 6)]),
        ([(1, 3)], 3, [(1, 3)]),  # one invoice over three pages: not split
        ([(2, 2), (2, 2)], 1, [(1, 1)]),  # out of range: clamped to the last page
        ([(1, 1), (2, 2), (2, 2), (3, 3)], 3, [(1, 1), (2, 2), (3, 3)]),  # two on page 2
        ([(2, 3)], 3, [(1, 3)]),  # a cover page joins the first bill
        ([(1, 1), (1, 1)], 1, [(1, 1)]),  # two receipts on one page
        ([], 2, [(1, 2)]),  # not a bill
    ],
)
def test_part_ranges(
    bills: list[tuple[int, int]], pages: int, expected: list[tuple[int, int]]
) -> None:
    given = [{"first_page": f, "last_page": last} for f, last in bills]
    assert part_ranges(given, pages) == expected


def test_part_ranges_skip_answers_without_a_first_page() -> None:
    given: list[dict[str, Any]] = [
        {"last_page": 2},
        {"first_page": "x"},
        {"first_page": 1},
        {"first_page": 3},
    ]
    assert part_ranges(given, 3) == [(1, 2), (3, 3)]


# --- Splitting ---


def test_four_invoices_on_four_pages_become_four_documents(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    router = fake_triage(monkeypatch, [answer([(1, 1), (2, 2), (3, 3), (4, 4)], 4), ONE_PAGE])
    original_id = upload_pdf(asha_client, pdf(4))["document_id"]

    original = document(asha.id, original_id)
    assert original.status == S.SPLIT
    assert original.rejection_reason is None
    assert path_of(asha.id, original.id)[-1] == ("triage", "split")
    found = parts(asha.id, original_id)
    pages = [(p.split_first_page, p.split_last_page) for p in found]
    assert pages == [(n, n) for n in (1, 2, 3, 4)]
    for n, part in enumerate(found, start=1):
        assert part.id == part_id(original.id, n)
        assert part.batch_id == original.batch_id
        assert part.page_count == 1
        assert part.original_key is None
        assert part.sha256 != original.sha256
        assert part.status == S.PROCESSED
        [text] = page_texts(asha.id, part.id)
        assert f"TEXT-OF-PAGE-{n}-END" in text
        # A part starts where its pages were checked, and goes through the rest on its own.
        assert path_of(asha.id, part.id) == [(None, "quality"), *FULL_PATH[3:]]
    # One triage call for the original, one for each part.
    assert len(router.requests) == 5
    assert all(len(r["images"]) == 1 for r in router.requests[1:])
    # Each part has its invoice; the original has none and is never counted.
    assert sorted(i.document_id for i in invoices(asha.id)) == sorted(p.id for p in found)


def test_running_triage_again_makes_no_more_parts(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    four = answer([(1, 1), (2, 2), (3, 3), (4, 4)], 4)
    fake_triage(monkeypatch, [four, ONE_PAGE, ONE_PAGE, ONE_PAGE, ONE_PAGE, four])
    original_id = uuid.UUID(upload_pdf(asha_client, pdf(4))["document_id"])
    before = {p.id for p in parts(asha.id, original_id)}

    # A message delivered again finds it past triage and does nothing.
    assert tasks.run_stage(tasks.STAGES["triage"], str(asha.id), str(original_id)) is False
    # The stage's work run again keeps the same parts.
    with user_session(asha.id) as db:
        original = db.get(Document, original_id)
        assert original is not None
        triage_document(db, original)
        db.commit()

    assert {p.id for p in parts(asha.id, original_id)} == before
    assert len(before) == 4
    assert len(documents(asha.id)) == 5


def test_invoices_of_different_lengths_split_by_page_range(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, [answer([(1, 2), (3, 3), (4, 6)], 6), ONE_PAGE])
    original_id = upload_pdf(asha_client, pdf(6))["document_id"]

    found = parts(asha.id, original_id)
    assert [(p.split_first_page, p.split_last_page, p.page_count) for p in found] == [
        (1, 2, 2),
        (3, 3, 1),
        (4, 6, 3),
    ]
    for part in found:
        assert part.split_first_page is not None and part.split_last_page is not None
        texts = page_texts(asha.id, part.id)
        pages = range(part.split_first_page, part.split_last_page + 1)
        assert all(f"TEXT-OF-PAGE-{n}-END" in t for n, t in zip(pages, texts, strict=True))


def test_one_invoice_over_three_pages_is_not_split(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, answer([(1, 3)], 3))
    original_id = upload_pdf(asha_client, pdf(3))["document_id"]

    assert path_of(asha.id, uuid.UUID(original_id)) == FULL_PATH
    assert parts(asha.id, original_id) == []


def test_one_page_with_two_receipts_needs_review_in_a_pdfs_words(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, answer([(1, 1), (1, 1)], 1))
    original_id = upload_pdf(asha_client, pdf(1))["document_id"]

    original = document(asha.id, original_id)
    assert original.status == S.NEEDS_REVIEW
    assert original.rejection_reason == SEVERAL_RECEIPTS_ON_PAGE
    assert "photo" not in SEVERAL_RECEIPTS_ON_PAGE
    assert parts(asha.id, original_id) == []


def test_a_photo_of_two_receipts_still_speaks_of_a_photo(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, "two_receipts")
    document_id = upload(asha_client, receipt())
    assert document(asha.id, document_id).rejection_reason == SEVERAL_RECEIPTS
    assert "—" not in SEVERAL_RECEIPTS + SEVERAL_RECEIPTS_ON_PAGE


def test_a_page_with_two_receipts_inside_a_longer_pdf_is_one_part_to_review(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    two_on_a_page = answer([(1, 1), (1, 1)], 1)
    fake_triage(
        monkeypatch,
        [answer([(1, 1), (2, 2), (2, 2), (3, 3)], 3), ONE_PAGE, two_on_a_page, ONE_PAGE],
    )
    original_id = upload_pdf(asha_client, pdf(3))["document_id"]

    found = parts(asha.id, original_id)
    assert [(p.split_first_page, p.status) for p in found] == [
        (1, S.PROCESSED),
        (2, S.NEEDS_REVIEW),
        (3, S.PROCESSED),
    ]
    assert found[1].rejection_reason == SEVERAL_RECEIPTS_ON_PAGE


def test_a_part_is_never_split_again(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, [answer([(1, 2), (3, 3)], 3), answer([(1, 1), (2, 2)], 2), ONE_PAGE])
    original_id = upload_pdf(asha_client, pdf(3))["document_id"]

    first, second = parts(asha.id, original_id)
    assert first.status != S.SPLIT and parts(asha.id, first.id) == []
    assert second.status == S.PROCESSED
    assert len(documents(asha.id)) == 3


def test_parts_are_queued_only_after_the_split_is_committed(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    seen: list[set[uuid.UUID]] = []

    def queue_parts(user_id: uuid.UUID, part_ids: list[uuid.UUID]) -> None:
        # What a worker would find: a fresh session sees every part.
        with user_session(user_id) as db:
            ids = set(part_ids)
            seen.append(set(db.scalars(select(Document.id).where(Document.id.in_(ids)))))
        assert seen[-1] == ids

    monkeypatch.setattr(tasks, "queue_parts", queue_parts)
    fake_triage(monkeypatch, answer([(1, 1), (2, 2)], 2))
    original_id = upload_pdf(asha_client, pdf(2))["document_id"]

    assert len(seen) == 1 and len(seen[0]) == 2
    # Not queued: they wait at quality, where the stuck-document job would pick them up.
    assert {p.status for p in parts(asha.id, original_id)} == {S.QUALITY}


def test_an_exact_re_upload_is_caught_and_makes_no_new_parts(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, [answer([(1, 1), (2, 2)], 2), ONE_PAGE])
    data = pdf(2)
    original_id = upload_pdf(asha_client, data)["document_id"]

    again = upload_pdf(asha_client, data)
    assert again["status"] == "duplicate"
    assert again["duplicate_of"] == original_id
    assert len(parts(asha.id, original_id)) == 2
    assert len(documents(asha.id)) == 4  # the original, its 2 parts, the re-upload


def test_parts_of_a_photo_scan_are_split_too(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    photo = {**answer([(1, 1), (2, 2)], 2), "source_kind": "photo"}
    fake_triage(monkeypatch, [photo, triage_fixture("amazon_invoice")])
    files = [
        ("files", ("page-1.jpg", receipt(), "image/jpeg")),
        ("files", ("page-2.jpg", receipt(size=(950, 1250)), "image/jpeg")),
    ]
    response = asha_client.post("/documents", files=files, data={"combine": "true"})
    assert response.status_code == 201, response.text
    original_id = response.json()["results"][0]["document_id"]

    assert document(asha.id, original_id).status == S.SPLIT
    found = parts(asha.id, original_id)
    assert [p.page_count for p in found] == [1, 1]
    assert all(p.mime == "image/jpeg" and p.status == S.PROCESSED for p in found)


def test_the_tiles_of_one_tall_screenshot_are_never_cut() -> None:
    def tile(source: str) -> DocumentPage:
        return DocumentPage(source_key=source)

    tall = Document(mime="image/png", split_from=None)
    tiles = [tile("shot.png"), tile("shot.png"), tile("shot.png")]
    three = answer([(1, 1), (2, 2), (3, 3)], 3)
    assert split_ranges(three, tall, tiles) == []
    # Two photos, the second tiled: only the second photo's first page can start a part.
    photos = [tile("a.jpg"), tile("b.jpg"), tile("b.jpg")]
    assert split_ranges(three, tall, photos) == [(1, 1), (2, 3)]
    # In a PDF every page comes from the one file, and any page can start a part.
    pdf_doc = Document(mime="application/pdf", split_from=None)
    assert split_ranges(three, pdf_doc, tiles) == [(1, 1), (2, 2), (3, 3)]


# --- Merges and near-duplicates ---


def candidate(split_from: uuid.UUID | None) -> merging.Candidate:
    doc = Document(id=uuid.uuid4(), split_from=split_from)
    return merging.Candidate(
        document=doc,
        invoice=Invoice(),
        merchant="noon",
        refs=frozenset({("order", "naeia1")}),
        has_total=True,
        untouched=True,
    )


def test_parts_of_one_split_are_never_merged_or_suggested() -> None:
    original = uuid.uuid4()
    assert merging.signal(candidate(original), candidate(original)) is None
    # The same pair from different uploads would be merged.
    assert merging.signal(candidate(None), candidate(None)) == MergeSignal.STRONG
    assert merging.signal(candidate(original), candidate(uuid.uuid4())) == MergeSignal.STRONG


def _numbered(invoice_no: str | None) -> dict[str, Any]:
    return {**extract_fixture("amazon_ae"), "invoice_no": invoice_no}


def test_parts_with_different_invoice_numbers_are_not_duplicates(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    monkeypatch.setattr(tasks, "CHECK_DUPLICATES", True)
    fake_triage(monkeypatch, [answer([(1, 1), (2, 2), (3, 3)], 3), ONE_PAGE])
    fake_extract(monkeypatch, [_numbered("INV-1"), _numbered("INV-2"), _numbered("INV-3")])
    original_id = upload_pdf(asha_client, pdf(3))["document_id"]

    assert [p.status for p in parts(asha.id, original_id)] == [S.PROCESSED] * 3


def test_parts_without_invoice_numbers_are_not_duplicates_by_date_and_total(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    monkeypatch.setattr(tasks, "CHECK_DUPLICATES", True)
    fake_triage(monkeypatch, [answer([(1, 1), (2, 2)], 2), ONE_PAGE])
    fake_extract(monkeypatch, [_numbered(None), _numbered(None)])
    original_id = upload_pdf(asha_client, pdf(2))["document_id"]

    found = parts(asha.id, original_id)
    assert [p.status for p in found] == [S.PROCESSED] * 2
    totals = {i.grand_total for i in invoices(asha.id)}
    assert totals == {Decimal("200.00")}  # same merchant, date and total: kept apart anyway


def test_parts_showing_the_same_invoice_number_are_still_duplicates(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    monkeypatch.setattr(tasks, "CHECK_DUPLICATES", True)
    fake_triage(monkeypatch, [answer([(1, 1), (2, 2)], 2), ONE_PAGE])
    fake_extract(monkeypatch, [_numbered("INV-1"), _numbered("INV-1")])
    original_id = upload_pdf(asha_client, pdf(2))["document_id"]

    assert [p.status for p in parts(asha.id, original_id)] == [S.PROCESSED, S.DUPLICATE]


# --- API ---


def test_the_api_shows_the_split_and_links_each_part_back(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, [answer([(1, 1), (2, 3)], 3), ONE_PAGE])
    result = upload_pdf(asha_client, pdf(3), name="noon-order.pdf")
    original_id = result["document_id"]
    found = parts(asha.id, original_id)

    detail = asha_client.get(f"/documents/{original_id}").json()
    assert detail["status"] == "split"
    shown = [(p["id"], p["split_first_page"], p["split_last_page"]) for p in detail["split_parts"]]
    assert shown == [(str(found[0].id), 1, 1), (str(found[1].id), 2, 3)]

    part = asha_client.get(f"/documents/{found[1].id}").json()
    assert part["split_from"] == original_id
    assert (part["split_first_page"], part["split_last_page"]) == (2, 3)
    assert part["split_from_filename"] == "noon-order.pdf"
    assert [p["id"] for p in part["split_parts"]] == [str(p.id) for p in found]
    assert part["has_file"] is False
    assert [p["page_no"] for p in part["pages"]] == [1, 2]
    assert asha_client.get(f"/documents/{found[1].id}/pages/2").status_code == 200

    batch_id = document(asha.id, original_id).batch_id
    batch = asha_client.get(f"/batches/{batch_id}").json()
    rows = [(d["id"], d["status"], d["split_from"]) for d in batch["documents"]]
    assert rows == [
        (original_id, "split", None),
        (str(found[0].id), "processed", original_id),
        (str(found[1].id), "processed", original_id),
    ]
    assert batch["counts"] == {"split": 1, "processed": 2}


def test_a_plain_document_has_no_split_fields(
    monkeypatch: pytest.MonkeyPatch, asha_client: TestClient
) -> None:
    document_id = upload(asha_client, receipt())
    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["split_from"] is None
    assert detail["split_parts"] == []
    assert detail["split_from_filename"] is None


# --- Isolation ---


def test_another_user_cant_see_or_point_at_a_users_parts(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient, db: Session
) -> None:
    fake_triage(monkeypatch, [answer([(1, 1), (2, 2)], 2), ONE_PAGE])
    original_id = uuid.UUID(upload_pdf(asha_client, pdf(2))["document_id"])
    found = parts(asha.id, original_id)
    ben = make_user(db, email="ben@example.com", name="Ben")

    with signed_in(ben.email) as ben_client:
        for doc_id in (original_id, *(p.id for p in found)):
            assert ben_client.get(f"/documents/{doc_id}").status_code == 404
    with user_session(ben.id) as ben_db:
        assert parts_of(ben_db, original_id) == []
        assert ben_db.scalars(select(Document)).all() == []
        # Ben can't hang a part of his own on Asha's document either.
        ben_db.add(
            Document(
                user_id=ben.id,
                source_channel="upload",
                original_filename="x.pdf",
                mime="application/pdf",
                size_bytes=0,
                sha256="a" * 64,
                status=S.QUALITY,
                split_from=original_id,
                split_first_page=1,
                split_last_page=1,
            )
        )
        with pytest.raises(IntegrityError):
            ben_db.flush()


def test_deleting_the_original_deletes_its_parts(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, [answer([(1, 1), (2, 2)], 2), ONE_PAGE])
    original_id = uuid.UUID(upload_pdf(asha_client, pdf(2))["document_id"])
    with user_session(asha.id) as db:
        original = db.get(Document, original_id)
        assert original is not None
        db.delete(original)
        db.commit()
    assert documents(asha.id) == []
    assert invoices(asha.id) == []

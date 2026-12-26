"""Several receipts in one photo or on one page: cropped into parts, or marked by hand (S-34.12).

The photos are made up in the test (`app.documents.receipt_photos`): receipts with printed lines
on a dark table, some tilted. Triage answers are recorded fixtures with counts and boxes changed;
no test calls an AI service.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.documents.cropping import (
    Box,
    choose_boxes,
    crop,
    cut,
    decode,
    detect_boxes,
    model_boxes,
    ordered,
)
from app.documents.receipt_photos import PAPER, receipts_photo
from app.documents.receipts import MARK_RECEIPTS
from app.documents.splitting import crop_id, parts_of
from app.models import Document, DocumentEvent, DocumentPage, DocumentStatus, User
from app.pipeline.quality import Grade
from app.pipeline.triage import triage_document
from app.storage import get_storage
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    FULL_PATH,
    fake_triage,
    path_of,
    receipt,
    skip_quality_gate,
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


@pytest.fixture(autouse=True)
def _pages_pass_quality(monkeypatch: pytest.MonkeyPatch) -> None:
    skip_quality_gate(monkeypatch)


ONE = triage_fixture("amazon_invoice")


def several(count: int, boxes: list[dict[str, int]] | None = None) -> dict[str, Any]:
    """Triage's answer for one photo holding `count` receipts, with `boxes` drawn by it."""
    return {
        **triage_fixture("two_receipts"),
        "receipts_in_image": count,
        "bills": [{"first_page": 1, "last_page": 1}] * count,
        "receipts_per_page": [count],
        "receipt_boxes": [{"page": 1, **b} for b in boxes or []],
    }


def halves(count: int) -> list[dict[str, int]]:
    """Boxes splitting the middle band of the photo into `count` columns."""
    step = 1000 // count
    return [
        {"left": n * step + 5, "top": 130, "right": (n + 1) * step - 5, "bottom": 870}
        for n in range(count)
    ]


def document(user_id: uuid.UUID, document_id: uuid.UUID | str) -> Document:
    with user_session(user_id) as db:
        return db.scalars(select(Document).where(Document.id == uuid.UUID(str(document_id)))).one()


def parts(user_id: uuid.UUID, original_id: uuid.UUID | str) -> list[Document]:
    with user_session(user_id) as db:
        return parts_of(db, uuid.UUID(str(original_id)))


def count_documents(user_id: uuid.UUID) -> int:
    with user_session(user_id) as db:
        return len(db.scalars(select(Document.id)).all())


def page_of(user_id: uuid.UUID, document_id: uuid.UUID) -> DocumentPage:
    with user_session(user_id) as db:
        return db.scalars(select(DocumentPage).where(DocumentPage.document_id == document_id)).one()


def is_paper(pixel: np.ndarray) -> bool:
    return bool(np.all(np.abs(pixel.astype(int) - np.array(PAPER)) < 40))


# --- Finding and cropping the receipts ---


@pytest.mark.parametrize(("count", "tilts"), [(2, ()), (3, ()), (2, (12, -6)), (3, (0, 8, -12))])
def test_each_receipt_is_found_and_cropped_upright(count: int, tilts: tuple[float, ...]) -> None:
    image = decode(receipts_photo(count, tilts=tilts))
    boxes = detect_boxes(image)

    assert len(boxes) == count
    assert [b.left for b in boxes] == sorted(b.left for b in boxes)  # left to right
    crops = crop(image, boxes, settings=get_settings())
    for piece in crops:
        assert piece.height > piece.width  # a receipt, standing up
        assert piece.grade.grade != Grade.FAIL
        pixels = decode(piece.data)
        # Deskewed: every corner is paper, none of the table shows.
        for y, x in ((3, 3), (3, -4), (-4, 3), (-4, -4)):
            assert is_paper(pixels[y, x]), (y, x)


def test_a_box_drawn_around_a_tilted_receipt_is_straightened() -> None:
    image = decode(receipts_photo(2, tilts=(10, 0)))
    drawn = Box(10, 80, 490, 920)  # around the first receipt, table showing at its corners
    pixels = cut(image, drawn)
    for y, x in ((3, 3), (3, -4), (-4, 3), (-4, -4)):
        assert is_paper(pixels[y, x]), (y, x)


def test_a_white_page_or_one_receipt_filling_the_photo_has_no_outlines() -> None:
    assert detect_boxes(decode(receipt())) == []


def test_touching_receipts_are_not_told_apart_by_their_outlines() -> None:
    image = decode(receipts_photo(2, width_share=1.0))
    assert len(detect_boxes(image)) != 2


def test_choosing_the_boxes() -> None:
    a, b, c = Box(0, 0, 300, 900), Box(350, 0, 650, 900), Box(700, 0, 1000, 900)
    assert choose_boxes([a, b], [], 2) == [a, b]
    assert choose_boxes([a], [a, b, c], 3) == [a, b, c]  # the outlines disagree: triage's boxes
    assert choose_boxes([a], [a, b], 3) is None  # neither has the count
    assert choose_boxes([a, b], [a, b], 1) is None  # one receipt: nothing to crop
    overlapping = [Box(0, 0, 600, 900), Box(100, 0, 700, 900)]
    assert choose_boxes([], overlapping, 2) is None


def test_boxes_from_json_and_in_reading_order() -> None:
    assert Box.from_json({"left": 900, "top": -5, "right": 100, "bottom": 1200}) == Box(
        100, 0, 900, 1000
    )
    assert Box.from_json({"left": 5, "top": 5, "right": 5, "bottom": 9}) is None
    assert Box.from_json({"left": "x"}) is None
    # Two rows: the upper row first, each row left to right, though the right box sits higher.
    upper_left, upper_right = Box(0, 40, 400, 400), Box(500, 10, 900, 380)
    lower = Box(100, 600, 500, 950)
    assert ordered([lower, upper_left, upper_right]) == [upper_left, upper_right, lower]
    answer = several(2, [{"left": 600, "top": 0, "right": 900, "bottom": 500}, halves(2)[0]])
    assert [b.left for b in model_boxes(answer)] == [5, 600]


# --- The pipeline crops them ---


def test_a_photo_of_three_receipts_becomes_three_parts(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    router = fake_triage(monkeypatch, [several(3), ONE])
    original_id = upload(asha_client, receipts_photo(3, tilts=(0, 8, -12)), name="table.jpg")

    original = document(asha.id, original_id)
    assert original.status == S.SPLIT
    assert original.rejection_reason is None
    assert path_of(asha.id, original_id)[-1] == ("triage", "split")
    found = parts(asha.id, original_id)
    assert len(found) == 3
    lefts = [p.split_box["left"] for p in found if p.split_box is not None]
    assert lefts == sorted(lefts) and len(lefts) == 3
    for part in found:
        box = Box.from_json(part.split_box)
        assert box is not None and box.corners is not None
        assert part.id == crop_id(original.id, 1, box)
        assert (part.split_first_page, part.split_last_page, part.page_count) == (1, 1, 1)
        assert part.status == S.PROCESSED
        assert part.mime == "image/jpeg"
        page = page_of(asha.id, part.id)
        assert page.height is not None and page.width is not None and page.height > page.width
        assert page.quality is not None and page.quality["grade"] != "fail"
        assert path_of(asha.id, part.id) == [(None, "quality"), *FULL_PATH[3:]]
    assert len(router.requests) == 4  # the photo, then each receipt on its own


def test_triage_boxes_crop_receipts_whose_outlines_touch(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, [several(2, halves(2)), ONE])
    photo = receipts_photo(2, width_share=1.0)
    original_id = upload(asha_client, photo)

    found = parts(asha.id, original_id)
    assert [p.split_box for p in found] == [{k: v for k, v in b.items()} for b in halves(2)]
    assert all(p.status == S.PROCESSED for p in found)


def test_counts_that_disagree_wait_for_the_receipts_to_be_marked(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, several(3))  # two receipts in the photo, three counted
    original_id = upload(asha_client, receipts_photo(2))

    original = document(asha.id, original_id)
    assert original.status == S.NEEDS_REVIEW
    assert original.rejection_reason == MARK_RECEIPTS
    assert original.receipt_boxes is not None and len(original.receipt_boxes) == 2  # proposed
    assert parts(asha.id, original_id) == []
    detail = asha_client.get(f"/documents/{original_id}").json()
    assert detail["mark_receipts_on"] == str(original_id)


def test_a_crop_too_small_to_read_waits_for_the_receipts_to_be_marked(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    tiny = [
        {"left": 100, "top": 100, "right": 150, "bottom": 150},
        {"left": 600, "top": 100, "right": 650, "bottom": 150},
    ]
    fake_triage(monkeypatch, several(2, tiny))
    original_id = upload(asha_client, receipts_photo(2, width_share=1.0))

    original = document(asha.id, original_id)
    assert original.status == S.NEEDS_REVIEW
    assert original.rejection_reason == MARK_RECEIPTS
    assert parts(asha.id, original_id) == []


def test_running_triage_again_keeps_the_same_crops(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, [several(2), ONE, ONE, several(2)])
    original_id = upload(asha_client, receipts_photo(2))
    before = [p.id for p in parts(asha.id, original_id)]

    with user_session(asha.id) as db:
        original = db.get(Document, original_id)
        assert original is not None
        triage_document(db, original)
        db.commit()

    assert [p.id for p in parts(asha.id, original_id)] == before
    assert len(before) == 2 and count_documents(asha.id) == 3
    after = document(asha.id, original_id)
    assert after.status == S.SPLIT and after.rejection_reason is None


def test_a_page_cut_from_a_longer_upload_is_cropped_too(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    pages = {
        **several(3),
        "bills": [{"first_page": 1, "last_page": 1}] + [{"first_page": 2, "last_page": 2}] * 2,
        "receipts_per_page": [1, 2],
    }
    fake_triage(monkeypatch, [pages, ONE, several(2), ONE])
    files = [
        ("files", ("one.jpg", receipt(), "image/jpeg")),
        ("files", ("two.jpg", receipts_photo(2), "image/jpeg")),
    ]
    response = asha_client.post("/documents", files=files, data={"combine": "true"})
    assert response.status_code == 201, response.text
    original_id = response.json()["results"][0]["document_id"]

    first, second = parts(asha.id, original_id)
    assert first.status == S.PROCESSED
    assert second.status == S.SPLIT  # its page held two receipts, each cropped
    crops = parts(asha.id, second.id)
    assert len(crops) == 2 and all(c.status == S.PROCESSED for c in crops)

    # The batch lists each part after what it was cut from, the crops with their boxes.
    batch_id = document(asha.id, original_id).batch_id
    rows = asha_client.get(f"/batches/{batch_id}").json()["documents"]
    assert [(r["id"], r["split_box"]) for r in rows] == [
        (original_id, None),
        (str(first.id), None),
        (str(second.id), None),
        *((str(c.id), c.split_box) for c in crops),
    ]


def test_a_crop_is_never_cropped_again(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, [several(2), several(2), ONE])
    original_id = upload(asha_client, receipts_photo(2))

    first, second = parts(asha.id, original_id)
    assert first.status == S.NEEDS_REVIEW and first.rejection_reason == MARK_RECEIPTS
    assert parts(asha.id, first.id) == []
    assert second.status == S.PROCESSED
    # Its receipts are marked on the photo it was cropped from.
    detail = asha_client.get(f"/documents/{first.id}").json()
    assert detail["mark_receipts_on"] == str(original_id)
    assert detail["split_box"] == first.split_box


# --- Marking the receipts ---


def waiting(monkeypatch: pytest.MonkeyPatch, client: TestClient) -> uuid.UUID:
    """A photo of two receipts whose counts disagree: it waits for its receipts to be marked."""
    fake_triage(monkeypatch, [several(3), ONE])
    return upload(client, receipts_photo(2))


LEFT = {"left": 60, "top": 100, "right": 440, "bottom": 900}
RIGHT = {"left": 560, "top": 100, "right": 940, "bottom": 900}


def test_marked_boxes_make_the_parts(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    original_id = waiting(monkeypatch, asha_client)
    shown = asha_client.get(f"/documents/{original_id}/receipts").json()
    assert len(shown["boxes"]) == 2
    assert shown["page_width"] == 1800 and shown["page_height"] == 1300

    response = asha_client.put(f"/documents/{original_id}/receipts", json={"boxes": [RIGHT, LEFT]})
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail["status"] == "split"
    assert [p["split_box"] for p in detail["split_parts"]] == [LEFT, RIGHT]
    assert detail["mark_receipts_on"] == str(original_id)  # they can be marked again
    found = parts(asha.id, original_id)
    assert [p.status for p in found] == [S.PROCESSED, S.PROCESSED]
    # Once cropped, the editor starts from the crops' boxes.
    again = asha_client.get(f"/documents/{original_id}/receipts").json()
    assert again["boxes"] == [LEFT, RIGHT]


def test_marking_the_same_boxes_again_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    original_id = waiting(monkeypatch, asha_client)
    url = f"/documents/{original_id}/receipts"
    assert asha_client.put(url, json={"boxes": [LEFT, RIGHT]}).status_code == 200
    before = [p.id for p in parts(asha.id, original_id)]
    with user_session(asha.id) as db:
        events = len(db.scalars(select(DocumentEvent.id)).all())

    assert asha_client.put(url, json={"boxes": [LEFT, RIGHT]}).status_code == 200

    assert [p.id for p in parts(asha.id, original_id)] == before
    assert count_documents(asha.id) == 3
    with user_session(asha.id) as db:
        assert len(db.scalars(select(DocumentEvent.id)).all()) == events


def test_changed_boxes_replace_only_the_crops_that_changed(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    original_id = waiting(monkeypatch, asha_client)
    url = f"/documents/{original_id}/receipts"
    assert asha_client.put(url, json={"boxes": [LEFT, RIGHT]}).status_code == 200
    kept, replaced = parts(asha.id, original_id)
    replaced_files = page_of(asha.id, replaced.id).file_key
    moved = {**RIGHT, "left": 550}

    response = asha_client.put(url, json={"boxes": [LEFT, moved]})
    assert response.status_code == 200, response.text

    found = parts(asha.id, original_id)
    assert [p.id for p in found] == [kept.id, found[1].id]
    assert found[1].id != replaced.id and found[1].split_box == moved
    assert found[1].status == S.PROCESSED
    assert count_documents(asha.id) == 3  # no duplicates
    assert not get_storage().exists(replaced_files)
    events = [e["to_status"] for e in response.json()["events"]]
    assert events[-2:] == ["split", "split"]


@pytest.mark.parametrize(
    ("boxes", "message"),
    [
        ([LEFT, {**LEFT, "left": 100}], "Two boxes overlap. Draw one box per receipt"),
        (
            [LEFT, {"left": 600, "top": 100, "right": 650, "bottom": 150}],
            "Receipt 2 is too small. Draw its box around the whole receipt",
        ),
        (
            [LEFT, {"left": 450, "top": 20, "right": 550, "bottom": 980}],  # the table between
            "Receipt 2 is too small to read. Mark it again",
        ),
    ],
)
def test_boxes_that_cant_be_cropped_are_refused_with_a_reason(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,
    asha_client: TestClient,
    boxes: list[dict[str, int]],
    message: str,
) -> None:
    original_id = waiting(monkeypatch, asha_client)
    response = asha_client.put(f"/documents/{original_id}/receipts", json={"boxes": boxes})
    assert response.status_code == 400
    assert response.json()["detail"] == message
    assert document(asha.id, original_id).status == S.NEEDS_REVIEW
    assert parts(asha.id, original_id) == []


@pytest.mark.parametrize(
    "boxes",
    [[], [{"left": 500, "top": 0, "right": 400, "bottom": 900}], [{**LEFT, "right": 1001}]],
)
def test_malformed_boxes_are_a_422(
    monkeypatch: pytest.MonkeyPatch, asha_client: TestClient, boxes: list[dict[str, int]]
) -> None:
    original_id = waiting(monkeypatch, asha_client)
    response = asha_client.put(f"/documents/{original_id}/receipts", json={"boxes": boxes})
    assert response.status_code == 422


def test_a_document_without_receipts_to_mark_is_a_409(
    monkeypatch: pytest.MonkeyPatch, asha_client: TestClient
) -> None:
    document_id = upload(asha_client, receipt())
    assert asha_client.get(f"/documents/{document_id}").json()["mark_receipts_on"] is None
    url = f"/documents/{document_id}/receipts"
    assert asha_client.get(url).status_code == 409
    assert asha_client.put(url, json={"boxes": [LEFT]}).status_code == 409


# --- Isolation ---


def test_another_user_cant_see_mark_or_point_at_a_users_crops(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient, db: Session
) -> None:
    fake_triage(monkeypatch, [several(2), ONE])
    original_id = upload(asha_client, receipts_photo(2))
    found = parts(asha.id, original_id)
    assert len(found) == 2
    ben = make_user(db, email="ben@example.com", name="Ben")

    with signed_in(ben.email) as ben_client:
        for doc_id in (original_id, *(p.id for p in found)):
            assert ben_client.get(f"/documents/{doc_id}").status_code == 404
        url = f"/documents/{original_id}/receipts"
        assert ben_client.get(url).status_code == 404
        assert ben_client.put(url, json={"boxes": [LEFT]}).status_code == 404
    assert len(parts(asha.id, original_id)) == 2
    with user_session(ben.id) as ben_db:
        assert parts_of(ben_db, original_id) == []
        assert ben_db.scalars(select(Document)).all() == []
        ben_db.add(
            Document(
                user_id=ben.id,
                source_channel="upload",
                original_filename="x.jpg",
                mime="image/jpeg",
                size_bytes=0,
                sha256="b" * 64,
                status=S.QUALITY,
                split_from=original_id,
                split_first_page=1,
                split_last_page=1,
                split_box=LEFT,
            )
        )
        with pytest.raises(IntegrityError):
            ben_db.flush()


def test_a_crop_holds_one_page_and_is_never_split(asha: User, db: Session) -> None:
    with user_session(asha.id) as scoped:
        original = Document(
            user_id=asha.id,
            source_channel="upload",
            original_filename="x.jpg",
            mime="image/jpeg",
            size_bytes=0,
            sha256="c" * 64,
            status=S.SPLIT,
        )
        scoped.add(original)
        scoped.flush()
        scoped.add(
            Document(
                user_id=asha.id,
                source_channel="upload",
                original_filename="x.jpg",
                mime="image/jpeg",
                size_bytes=0,
                sha256="d" * 64,
                status=S.SPLIT,
                split_from=original.id,
                split_first_page=1,
                split_last_page=1,
                split_box=LEFT,
            )
        )
        with pytest.raises(IntegrityError):
            scoped.flush()

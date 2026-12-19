"""Tall image tiling and screenshot detection (S-5.4).

Fixtures are generated here: a long white "screenshot" with a red band where two tiles overlap,
and small images with or without camera EXIF tags.
"""

import io
import itertools
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.models import Document, DocumentPage, DocumentStatus, User
from app.pipeline.preprocess import (
    SCREENSHOT,
    TILE_OVERLAP,
    prepare_image,
    preprocess_document,
    tile_spans,
)
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import skip_quality_gate, status_of, upload

LIMITS: dict[str, Any] = {
    "max_long_edge": 2000,
    "max_pixels": 100_000_000,
    "jpeg_quality": 90,
    "tile_ratio": 2.5,
}
WHITE, RED = (255, 255, 255), (220, 30, 30)
MAKE, MODEL, EXIF_IFD, EXPOSURE_TIME = 0x010F, 0x0110, 0x8769, 0x829A
IMAGE_DESCRIPTION, USER_COMMENT = 0x010E, 0x9286


def image_bytes(
    size: tuple[int, int], fmt: str = "PNG", exif: Image.Exif | None = None, band: int | None = None
) -> bytes:
    """A white image of `size`, optionally with a 50-row red band starting at row `band`."""
    image = Image.new("RGB", size, WHITE)
    if band is not None:
        image.paste(RED, (0, band, size[0], band + 50))
    out = io.BytesIO()
    extra = {"exif": exif.tobytes()} if exif is not None else {}
    image.save(out, fmt, **extra)
    return out.getvalue()


def camera_exif() -> Image.Exif:
    exif = Image.Exif()
    exif[MAKE], exif[MODEL] = "Apple", "iPhone 15 Pro"
    return exif


def is_red(data: bytes, xy: tuple[int, int]) -> bool:
    r, g, b = Image.open(io.BytesIO(data)).convert("RGB").getpixel(xy)  # type: ignore[misc]
    return bool(r > 150 and g < 100 and b < 100)


# --- Tiling maths ---


@pytest.mark.parametrize("size", [(1080, 1920), (1080, 2700), (3000, 2000), (1, 2)])
def test_an_image_up_to_the_ratio_is_one_tile(size: tuple[int, int]) -> None:
    width, height = size
    assert tile_spans(width, height, max_ratio=2.5) == [(0, height)]


def test_a_1080_by_6000_screenshot_is_three_overlapping_tiles() -> None:
    assert tile_spans(1080, 6000, max_ratio=2.5) == [(0, 2143), (1928, 4071), (3857, 6000)]


@pytest.mark.parametrize(
    "size", [(1080, 2701), (1080, 6000), (1179, 20000), (750, 9999), (100, 1000), (1440, 3601)]
)
@pytest.mark.parametrize("ratio", [2.0, 2.5, 3.0])
def test_tiles_cover_the_image_in_order_with_overlap_and_within_the_ratio(
    size: tuple[int, int], ratio: float
) -> None:
    width, height = size
    if height <= width * ratio:
        pytest.skip("not tall at this ratio")
    spans = tile_spans(width, height, max_ratio=ratio)
    heights = {bottom - top for top, bottom in spans}
    assert len(heights) == 1  # every tile the same height
    tile = heights.pop()
    assert len(spans) >= 2
    assert spans[0][0] == 0 and spans[-1][1] == height
    assert tile <= width * ratio + 1  # rounding up can add a pixel
    for (top, bottom), (next_top, _) in itertools.pairwise(spans):
        assert top < next_top  # in order
        assert bottom - next_top >= TILE_OVERLAP * tile - 1  # overlap at least 10%
    # The fewest tiles: one fewer couldn't cover the image with 10% overlap within the ratio.
    fewer = len(spans) - 1
    assert width * ratio * (fewer - (fewer - 1) * TILE_OVERLAP) < height


def test_the_ratio_is_a_setting() -> None:
    assert len(tile_spans(1080, 6000, max_ratio=2.5)) == 3
    assert len(tile_spans(1080, 6000, max_ratio=1.5)) == 5
    assert tile_spans(1080, 6000, max_ratio=6.0) == [(0, 6000)]


# --- prepare_image ---


def test_a_tall_screenshot_becomes_overlapping_pages_that_keep_their_width() -> None:
    # The red band at rows 2000-2050 lies where tile 1 (0-2143) and tile 2 (1928-4071) overlap.
    pages = prepare_image(image_bytes((1080, 6000), band=2000), **LIMITS)
    assert len(pages) == 3
    # Each 1080x2143 tile only shrinks to the 2000px long edge, not to 360px wide.
    assert [(p.width, p.height) for p in pages] == [(1008, 2000)] * 3
    assert all(p.mime == "image/png" and p.source_kind == SCREENSHOT for p in pages)
    scale = 2000 / 2143
    assert is_red(pages[0].data, (500, round(2025 * scale)))  # near the bottom of page 1
    assert is_red(pages[1].data, (500, round((2025 - 1928) * scale)))  # near the top of page 2
    assert not is_red(pages[2].data, (500, 100))


def test_a_tall_photo_is_tiled_too() -> None:
    pages = prepare_image(image_bytes((800, 4000), "JPEG", camera_exif()), **LIMITS)
    assert len(pages) == 3
    assert all(p.mime == "image/jpeg" and p.source_kind is None for p in pages)


# --- Screenshot detection ---


def test_a_png_without_camera_exif_is_a_screenshot() -> None:
    [page] = prepare_image(image_bytes((1600, 900)), **LIMITS)
    assert page.source_kind == SCREENSHOT


def test_a_png_with_camera_exif_is_not_a_screenshot() -> None:
    [page] = prepare_image(image_bytes((1600, 900), "PNG", camera_exif()), **LIMITS)
    assert page.source_kind is None


@pytest.mark.parametrize("size", [(1170, 2532), (1080, 2400), (750, 1334)])
def test_a_phone_screen_sized_jpeg_without_camera_exif_is_a_screenshot(
    size: tuple[int, int],
) -> None:
    [page] = prepare_image(image_bytes(size, "JPEG"), **LIMITS)
    assert page.source_kind == SCREENSHOT


def test_a_phone_screen_sized_jpeg_from_a_camera_is_not_a_screenshot() -> None:
    [page] = prepare_image(image_bytes((1170, 2532), "JPEG", camera_exif()), **LIMITS)
    assert page.source_kind is None


def test_exposure_data_alone_counts_as_camera_exif() -> None:
    exif = Image.Exif()
    exif.get_ifd(EXIF_IFD)[EXPOSURE_TIME] = 0.01
    [page] = prepare_image(image_bytes((1170, 2532), "JPEG", exif), **LIMITS)
    assert page.source_kind is None


def ios_screenshot_exif(*, description: bool = True, comment: bool = True) -> Image.Exif:
    """What iOS writes into a screenshot (also after cropping): no camera tags, just a label."""
    exif = Image.Exif()
    if description:
        exif[IMAGE_DESCRIPTION] = "Screenshot"
    if comment:
        exif.get_ifd(EXIF_IFD)[USER_COMMENT] = b"ASCII\x00\x00\x00Screenshot"
    return exif


@pytest.mark.parametrize(
    "labels", [{}, {"description": False}, {"comment": False}], ids=["both", "comment", "desc"]
)
def test_a_cropped_iphone_screenshot_saved_as_jpeg_is_a_screenshot(labels: dict[str, bool]) -> None:
    # 1170 wide but cropped to 1.56:1, so not a phone screen's shape any more.
    data = image_bytes((1170, 1826), "JPEG", ios_screenshot_exif(**labels))
    [page] = prepare_image(data, **LIMITS)
    assert page.source_kind == SCREENSHOT


def test_a_screenshot_label_with_camera_exif_is_not_a_screenshot() -> None:
    exif = camera_exif()
    exif[IMAGE_DESCRIPTION] = "Screenshot"
    [page] = prepare_image(image_bytes((1170, 1826), "JPEG", exif), **LIMITS)
    assert page.source_kind is None


@pytest.mark.parametrize("size", [(4000, 3000), (1080, 1080), (1000, 2000)])
def test_other_jpegs_without_exif_are_not_screenshots(size: tuple[int, int]) -> None:
    [page] = prepare_image(image_bytes(size, "JPEG"), **LIMITS)
    assert page.source_kind is None


# --- The preprocess stage ---


@pytest.fixture(autouse=True)
def no_quality_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """These fixtures are small flat-colour images: the quality gate would stop them. It has its
    own tests (test_quality.py)."""
    skip_quality_gate(monkeypatch)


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


def test_an_uploaded_tall_screenshot_is_stored_as_pages_in_order(
    asha: User, asha_client: TestClient
) -> None:
    document_id = upload(asha_client, image_bytes((1080, 6000)), "Screenshot.png")
    assert status_of(asha.id, document_id) == DocumentStatus.PROCESSED

    rows = pages_of(asha.id, document_id)
    prefix = f"{asha.id}/{document_id}"
    assert [(r.page_no, r.file_key, r.source_key, r.source_kind) for r in rows] == [
        (n, f"{prefix}/pages/00{n}.png", f"{prefix}/original.png", SCREENSHOT) for n in (1, 2, 3)
    ]
    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["page_count"] == 3
    assert [p["height"] for p in detail["pages"]] == [2000, 2000, 2000]

    # Running the stage again gives the same three pages, not more.
    with user_session(asha.id) as db:
        document = db.scalars(select(Document).where(Document.id == document_id)).one()
        preprocess_document(db, document)
        db.commit()
    assert [r.file_key for r in pages_of(asha.id, document_id)] == [r.file_key for r in rows]


def test_a_combined_upload_numbers_tiles_and_files_in_order(
    asha: User, asha_client: TestClient
) -> None:
    files = [
        ("files", ("long.png", image_bytes((1080, 6000)), "application/octet-stream")),
        ("files", ("photo.jpg", image_bytes((400, 300), "JPEG", camera_exif()), "image/jpeg")),
    ]
    response = asha_client.post("/documents", files=files, data={"combine": "true"})
    document_id = uuid.UUID(response.json()["results"][0]["document_id"])
    assert status_of(asha.id, document_id) == DocumentStatus.PROCESSED

    rows = pages_of(asha.id, document_id)
    prefix = f"{asha.id}/{document_id}/originals"
    assert [(r.page_no, r.source_key, r.source_kind) for r in rows] == [
        (1, f"{prefix}/001.png", SCREENSHOT),
        (2, f"{prefix}/001.png", SCREENSHOT),
        (3, f"{prefix}/001.png", SCREENSHOT),
        (4, f"{prefix}/002.jpg", None),
    ]

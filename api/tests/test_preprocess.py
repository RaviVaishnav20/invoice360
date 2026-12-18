"""Image preprocessing: rotation, HEIC, metadata, size and pixel limits, pages (S-5.2).

Fixtures are generated here rather than committed: a sideways JPEG and HEIC carry EXIF orientation
and GPS like a phone photo, and an oversized PNG only claims huge dimensions in its header.
"""

import io
import struct
import uuid
import zlib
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
    TOO_LARGE,
    UNREADABLE,
    ImageRejected,
    prepare_image,
    preprocess_document,
)
from app.storage import get_storage
from tests.conftest import TEST_STORAGE_PATH
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import events_of, skip_quality_gate, status_of, upload

ORIENTATION = 0x0112
GPS_IFD = 0x8825
ROTATE_90_CW = 6  # EXIF orientation of a phone held sideways
LIMITS: dict[str, Any] = {
    "max_long_edge": 2000,
    "max_pixels": 100_000_000,
    "jpeg_quality": 90,
    "tile_ratio": 2.5,
}
RED, BLUE = (220, 30, 30), (30, 30, 220)


# --- Fixtures ---


def sideways_photo(fmt: str, size: tuple[int, int] = (400, 200)) -> bytes:
    """A landscape-stored photo with a blue mark at its stored top-left, EXIF orientation 6
    (shown rotated 90° clockwise, so upright it's portrait with the mark top-right), GPS, a
    camera model and XMP."""
    image = Image.new("RGB", size, RED)
    image.paste(BLUE, (0, 0, 60, 60))
    exif = Image.Exif()
    exif[ORIENTATION] = ROTATE_90_CW
    exif[0x0110] = "iPhone 15 Pro"
    gps = exif.get_ifd(GPS_IFD)
    gps[1], gps[2] = "N", (25.0, 12.0, 30.0)
    gps[3], gps[4] = "E", (55.0, 16.0, 10.0)
    out = io.BytesIO()
    xmp = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><secret>home</secret></x:xmpmeta>'
    extra = {"xmp": xmp} if fmt == "JPEG" else {}
    image.save(out, fmt, exif=exif.tobytes(), quality=90, **extra)
    return out.getvalue()


def png_claiming(width: int, height: int) -> bytes:
    """A tiny PNG whose header says `width` by `height`: decoding it would need gigabytes."""
    out = io.BytesIO()
    Image.new("L", (1, 1)).save(out, "PNG")
    data = bytearray(out.getvalue())
    ihdr = struct.pack(">II", width, height) + bytes(data[24:29])
    data[16:29] = ihdr
    data[29:33] = struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))
    return bytes(data)


def has_no_metadata(data: bytes) -> bool:
    image = Image.open(io.BytesIO(data))
    return (
        not image.getexif()
        and "exif" not in image.info
        and "xmp" not in image.info
        and b"Exif" not in data
        and b"secret" not in data
        and b"iPhone" not in data
    )


def pixel(data: bytes, xy: tuple[int, int]) -> tuple[int, ...]:
    return Image.open(io.BytesIO(data)).convert("RGB").getpixel(xy)  # type: ignore[return-value]


def is_blue(rgb: tuple[int, ...]) -> bool:
    return rgb[2] > 150 and rgb[0] < 100


# --- prepare_image ---


def test_a_sideways_jpeg_ends_up_upright_without_metadata() -> None:
    [page] = prepare_image(sideways_photo("JPEG"), **LIMITS)
    assert (page.width, page.height) == (200, 400)
    assert page.mime == "image/jpeg"
    assert is_blue(pixel(page.data, (190, 10)))  # stored top-left → upright top-right
    assert not is_blue(pixel(page.data, (10, 10)))
    assert has_no_metadata(page.data)


def test_a_sideways_iphone_heic_becomes_an_upright_jpeg_without_gps() -> None:
    source = sideways_photo("HEIF")
    assert Image.open(io.BytesIO(source)).getexif().get_ifd(GPS_IFD)  # the fixture has GPS
    [page] = prepare_image(source, **LIMITS)
    assert page.mime == "image/jpeg"
    assert Image.open(io.BytesIO(page.data)).format == "JPEG"
    assert (page.width, page.height) == (200, 400)
    assert is_blue(pixel(page.data, (190, 10)))
    assert has_no_metadata(page.data)


def test_a_large_photo_is_shrunk_to_the_long_edge() -> None:
    out = io.BytesIO()
    Image.new("RGB", (4000, 3000), RED).save(out, "JPEG")
    [page] = prepare_image(out.getvalue(), **LIMITS)
    assert (page.width, page.height) == (2000, 1500)


def test_a_small_image_is_not_enlarged() -> None:
    out = io.BytesIO()
    Image.new("RGB", (300, 120), RED).save(out, "JPEG")
    [page] = prepare_image(out.getvalue(), **LIMITS)
    assert (page.width, page.height) == (300, 120)


def test_the_long_edge_is_a_setting() -> None:
    out = io.BytesIO()
    Image.new("RGB", (1200, 600), RED).save(out, "JPEG")
    [page] = prepare_image(out.getvalue(), **{**LIMITS, "max_long_edge": 600})
    assert (page.width, page.height) == (600, 300)


def test_a_png_screenshot_stays_png_with_transparency_on_white() -> None:
    out = io.BytesIO()
    Image.new("RGBA", (100, 50), (0, 0, 0, 0)).save(out, "PNG")
    [page] = prepare_image(out.getvalue(), **LIMITS)
    assert page.mime == "image/png"
    assert pixel(page.data, (5, 5)) == (255, 255, 255)


@pytest.mark.parametrize(
    "dimensions",
    [
        (20_000, 6_000),  # 120 megapixels: over our limit, under Pillow's own
        (60_000, 60_000),  # 3.6 gigapixels: over both
    ],
)
def test_huge_images_are_refused_before_decoding(dimensions: tuple[int, int]) -> None:
    with pytest.raises(ImageRejected) as refused:
        prepare_image(png_claiming(*dimensions), **LIMITS)
    assert refused.value.code == TOO_LARGE


def test_the_pixel_limit_is_a_setting() -> None:
    out = io.BytesIO()
    Image.new("RGB", (1500, 1000), RED).save(out, "JPEG")
    with pytest.raises(ImageRejected):
        prepare_image(out.getvalue(), **{**LIMITS, "max_pixels": 1_000_000})


def test_a_corrupt_image_is_refused_as_unreadable() -> None:
    with pytest.raises(ImageRejected) as refused:
        prepare_image(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + uuid.uuid4().bytes * 8, **LIMITS)
    assert refused.value.code == UNREADABLE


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


def stored_files() -> set[str]:
    return {
        str(p.relative_to(TEST_STORAGE_PATH)) for p in TEST_STORAGE_PATH.rglob("*") if p.is_file()
    }


def test_an_uploaded_sideways_heic_is_shown_as_an_upright_jpeg_page(
    asha: User, asha_client: TestClient
) -> None:
    document_id = upload(asha_client, sideways_photo("HEIF"), "IMG_0001.HEIC")
    assert status_of(asha.id, document_id) == DocumentStatus.PROCESSED

    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["mime"] == "image/heic"  # the upload itself is unchanged
    assert detail["page_count"] == 1
    assert detail["pages"] == [
        {"page_no": 1, "mime": "image/jpeg", "width": 200, "height": 400, "pdf_kind": None}
    ]
    page = asha_client.get(f"/documents/{document_id}/pages/1")
    assert page.headers["content-type"] == "image/jpeg"
    assert has_no_metadata(page.content)
    assert is_blue(pixel(page.content, (190, 10)))

    [row] = pages_of(asha.id, document_id)
    assert row.file_key == f"{asha.id}/{document_id}/pages/001.jpg"
    assert row.source_key == f"{asha.id}/{document_id}/original.heic"
    assert stored_files() == {row.file_key, row.source_key}


def test_a_combined_upload_gets_one_processed_page_per_file(
    asha: User, asha_client: TestClient
) -> None:
    out = io.BytesIO()
    Image.new("RGBA", (50, 80), RED).save(out, "PNG")
    files = [
        ("files", ("p1.jpg", sideways_photo("JPEG"), "application/octet-stream")),
        ("files", ("p2.png", out.getvalue(), "application/octet-stream")),
    ]
    response = asha_client.post("/documents", files=files, data={"combine": "true"})
    document_id = uuid.UUID(response.json()["results"][0]["document_id"])
    assert status_of(asha.id, document_id) == DocumentStatus.PROCESSED

    rows = pages_of(asha.id, document_id)
    prefix = f"{asha.id}/{document_id}"
    assert [(r.page_no, r.file_key, r.source_key, r.mime) for r in rows] == [
        (1, f"{prefix}/pages/001.jpg", f"{prefix}/originals/001.jpg", "image/jpeg"),
        (2, f"{prefix}/pages/002.png", f"{prefix}/originals/002.png", "image/png"),
    ]
    assert [(r.width, r.height) for r in rows] == [(200, 400), (50, 80)]


def test_running_the_stage_again_creates_no_extra_pages_or_files(
    asha: User, asha_client: TestClient
) -> None:
    document_id = upload(asha_client, sideways_photo("JPEG"))
    before = [(r.id, r.file_key) for r in pages_of(asha.id, document_id)]
    files_before = stored_files()
    page_before = get_storage().open(before[0][1]).read()

    with user_session(asha.id) as db:
        document = db.scalars(select(Document).where(Document.id == document_id)).one()
        preprocess_document(db, document)
        preprocess_document(db, document)
        db.commit()
        assert document.page_count == 1

    after = pages_of(asha.id, document_id)
    assert [r.file_key for r in after] == [key for _, key in before]
    assert stored_files() == files_before
    assert get_storage().open(after[0].file_key).read() == page_before  # same result


def test_a_huge_image_fails_cleanly_with_a_reason(asha: User, asha_client: TestClient) -> None:
    document_id = upload(asha_client, png_claiming(60_000, 60_000), "bomb.png")
    assert status_of(asha.id, document_id) == DocumentStatus.FAILED

    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["rejection_reason"] == "Image is too large — upload a smaller photo or screenshot"
    last = events_of(asha.id, document_id)[-1]
    assert (last.from_status, last.to_status) == ("preprocessing", "failed")
    assert last.details == {
        "stage": "preprocess",
        "error": "ImageRejected",
        "reason": "too_large",
        "page_no": 1,
    }
    # The page is left as uploaded; no page image was written.
    [row] = pages_of(asha.id, document_id)
    assert row.file_key == row.source_key
    assert stored_files() == {row.source_key}

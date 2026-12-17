"""Preprocessing of image documents (S-5.2, architecture §4.1 stage 2, §15).

Every uploaded image becomes one page image:

- refused when it has more than `IMAGE_MAX_PIXELS` pixels, checked from the header before any
  pixel is decoded (decompression bombs), or when it can't be read at all;
- turned upright from its EXIF orientation (HEIC is already upright when decoded);
- HEIC, WebP and JPEG are saved as JPEG; PNG (screenshots) stays PNG, so text stays sharp;
- shrunk so its longer side is at most `IMAGE_MAX_LONG_EDGE` pixels;
- saved with no metadata at all: no EXIF (GPS, camera, times), XMP or text chunks. Only the
  colour profile is kept.

The stage reads each page's `source_key` (the file as uploaded), writes `pages/{NNN}.{ext}` and
replaces the document's `document_pages` rows in one transaction. Running it again on the same
document gives the same pages and files, never extra rows.

PDFs are rendered in S-5.3; for now they pass through untouched.
"""

import io
import logging
import warnings
from collections.abc import Sequence
from dataclasses import dataclass

import pillow_heif
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.documents.filetypes import PDF
from app.documents.keys import page_key
from app.documents.states import transition
from app.models import Document, DocumentPage, DocumentStatus
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

pillow_heif.register_heif_opener()

TOO_LARGE = "too_large"
UNREADABLE = "unreadable"
REASONS = {
    TOO_LARGE: "Image is too large to process.",
    UNREADABLE: "Image could not be read.",
}


class ImageRejected(Exception):
    """An image the pipeline refuses. `code` is one of `REASONS`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class PageImage:
    data: bytes
    ext: str
    mime: str
    width: int
    height: int


def _flatten(image: Image.Image) -> Image.Image:
    """RGB, with any transparency laid over white."""
    if image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    if image.mode in ("L", "RGB"):
        return image.copy()
    return image.convert("RGB")


def prepare_image(
    data: bytes, *, max_long_edge: int, max_pixels: int, jpeg_quality: int
) -> PageImage:
    """One page image from an uploaded image's bytes. Raises `ImageRejected`."""
    try:
        with warnings.catch_warnings():
            # Our own pixel limit below is the one that applies.
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(data))
            width, height = image.size  # from the header: nothing decoded yet
            if width * height > max_pixels:
                raise ImageRejected(TOO_LARGE)
            source_format = image.format
            image.seek(0)  # the first frame of an animated WebP
            image.load()
    except Image.DecompressionBombError:
        raise ImageRejected(TOO_LARGE) from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        # Truncated or corrupt files. The error text isn't kept: it can quote the file.
        raise ImageRejected(UNREADABLE) from None

    icc_profile = image.info.get("icc_profile")
    upright = _flatten(ImageOps.exif_transpose(image))
    upright.thumbnail((max_long_edge, max_long_edge), Image.Resampling.LANCZOS)
    upright.info = {}  # drop EXIF, XMP and the rest so nothing is copied into the output

    out = io.BytesIO()
    extra = {"icc_profile": icc_profile} if icc_profile else {}
    if source_format == "PNG":
        upright.save(out, "PNG", **extra)
        ext, mime = "png", "image/png"
    else:
        upright.save(out, "JPEG", quality=jpeg_quality, **extra)
        ext, mime = "jpg", "image/jpeg"
    return PageImage(out.getvalue(), ext, mime, upright.width, upright.height)


def _sources(db: Session, document: Document) -> list[str]:
    """The uploaded files to make pages from, in page order."""
    keys = db.scalars(
        select(DocumentPage.source_key)
        .where(DocumentPage.document_id == document.id)
        .order_by(DocumentPage.page_no)
    ).all()
    if not keys and document.original_key is not None:
        return [document.original_key]
    return list(dict.fromkeys(keys))


def _read(storage: Storage, key: str) -> bytes:
    with storage.open(key) as handle:
        return handle.read()


def _replace_pages(
    db: Session, storage: Storage, document: Document, pages: Sequence[tuple[str, PageImage]]
) -> None:
    """Write the page images and make them the document's only `document_pages` rows."""
    old_keys = set(
        db.scalars(select(DocumentPage.file_key).where(DocumentPage.document_id == document.id))
    )
    new_rows: list[DocumentPage] = []
    for page_no, (source, page) in enumerate(pages, start=1):
        key = page_key(document.user_id, document.id, page_no, page.ext)
        storage.save(key, io.BytesIO(page.data))
        new_rows.append(
            DocumentPage(
                user_id=document.user_id,
                document_id=document.id,
                page_no=page_no,
                file_key=key,
                source_key=source,
                mime=page.mime,
                width=page.width,
                height=page.height,
            )
        )
    db.execute(delete(DocumentPage).where(DocumentPage.document_id == document.id))
    db.add_all(new_rows)
    document.page_count = len(new_rows)
    db.flush()
    # Page images left from an earlier run (say a PNG page that is now a JPEG); never an upload.
    keep = {row.file_key for row in new_rows} | {row.source_key for row in new_rows}
    for key in old_keys - keep:
        storage.delete_prefix(key)


def preprocess_document(db: Session, document: Document, storage: Storage | None = None) -> None:
    """The preprocess stage's work for one document. On a refused image the document becomes
    `failed` with a reason the user can read, and its pages are left as uploaded."""
    if document.mime == PDF.mime:
        return  # S-5.3
    storage = storage or get_storage()
    settings = get_settings()
    pages: list[tuple[str, PageImage]] = []
    for source in _sources(db, document):
        try:
            page = prepare_image(
                _read(storage, source),
                max_long_edge=settings.image_max_long_edge,
                max_pixels=settings.image_max_pixels,
                jpeg_quality=settings.image_jpeg_quality,
            )
        except ImageRejected as exc:
            log.info("preprocess: document %s refused: %s", document.id, exc.code)
            document.rejection_reason = REASONS[exc.code]
            transition(
                db,
                document,
                DocumentStatus.FAILED,
                {
                    "stage": "preprocess",
                    "error": "ImageRejected",
                    "reason": exc.code,
                    "page_no": len(pages) + 1,
                },
            )
            return
        pages.append((source, page))
    _replace_pages(db, storage, document, pages)

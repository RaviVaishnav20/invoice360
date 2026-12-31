"""Preprocessing of image and PDF documents (S-5.2, S-5.3, architecture §4.1 stage 2, §15).

Every uploaded image becomes one page image:

- refused when it has more than `IMAGE_MAX_PIXELS` pixels, checked from the header before any
  pixel is decoded (decompression bombs), or when it can't be read at all;
- turned upright from its EXIF orientation (HEIC is already upright when decoded);
- HEIC, WebP and JPEG are saved as JPEG; PNG (screenshots) stays PNG, so text stays sharp;
- cut into overlapping tiles when it is very tall (S-5.4): when height ÷ width is over
  `IMAGE_TILE_RATIO`, it becomes the fewest equal tiles no taller than that ratio, each
  overlapping the next by `TILE_OVERLAP` of a tile's height, stored as pages in order. Tiles are
  cut from the full-size image, so a long screenshot's text isn't shrunk away;
- shrunk so its longer side is at most `IMAGE_MAX_LONG_EDGE` pixels;
- marked `source_kind = screenshot` when it has no camera EXIF data and is a PNG, the size of a
  phone screen, or labelled "Screenshot" in its EXIF (iOS does, also on cropped screenshots);
- saved with no metadata at all: no EXIF (GPS, camera, times), XMP or text chunks. Only the
  colour profile is kept.

The stage reads each page's `source_key` (the file as uploaded), writes `pages/{NNN}.{ext}` and
replaces the document's `document_pages` rows in one transaction. Running it again on the same
document gives the same pages and files, never extra rows.

A PDF becomes one page per PDF page (S-5.3):

- a password-protected PDF is opened, in memory only, with one of the user's saved passwords
  (S-24.2, `app.passwords.unlock`); when none works it stops at `password_needed` ("Password
  protected"), and the user is asked for it (S-24.3, `app.passwords.prompt`);
- one with more than `STATEMENT_MAX_PAGES` pages, or one that can't be read, becomes `failed`.
  One with more than `PDF_MAX_PAGES` goes on, and fails at triage unless it is a bank or card
  statement (S-34.7);
- each page is rendered at `PDF_RENDER_DPI` (fewer pixels when a huge page would pass
  `IMAGE_MAX_PIXELS`), and its built-in text layer is stored with the page;
- a page with at least `PDF_TEXT_MIN_CHARS` characters of text is `digital` and saved as PNG, so
  its text stays sharp; one with less is `scanned` (a picture of a page) and saved as JPEG.
  A digital page also keeps its markdown (`app.pipeline.page_markdown`, S-34.24), which a
  statement page can be read from instead of its image.

The PDF itself is never changed, nor stored unlocked: all its pages keep it as their `source_key`.

A text file (S-34.32), such as an order page copied into a `.txt`, is laid out as a PDF and goes on
as one: its pages are drawn, and its text is their text layer.

A CSV or Excel statement (S-25.4) has no pages: it is only checked to read as a table
(`app.statements.tabular`), and becomes `failed` when it doesn't.
"""

import html
import io
import logging
import math
import warnings
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import pillow_heif
import pymupdf
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.documents.filetypes import PDF, TABLE_MIMES, TEXT, decode_text
from app.documents.keys import document_prefix, page_key
from app.documents.states import transition
from app.models import Document, DocumentPage, DocumentStatus
from app.passwords.unlock import unlock as unlock_with_saved_passwords
from app.pipeline.page_markdown import page_markdown
from app.statements.tabular import TableUnreadable, read_table
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

pillow_heif.register_heif_opener()
# MuPDF prints problems with a file to stderr, sometimes quoting it; we report our own reason.
pymupdf.TOOLS.mupdf_display_errors(False)
pymupdf.TOOLS.mupdf_display_warnings(False)

TOO_LARGE = "too_large"
UNREADABLE = "unreadable"
TOO_MANY_PAGES = "too_many_pages"
PDF_TOO_LONG = "pdf_too_long"
PDF_UNREADABLE = "pdf_unreadable"
TABLE_UNREADABLE = "table_unreadable"
TEXT_UNREADABLE = "text_unreadable"
TEXT_TOO_LONG = "text_too_long"
# What the user reads: the problem, then what to do (S-6.3).
REASONS = {
    TOO_LARGE: "Image is too large — upload a smaller photo or screenshot",
    UNREADABLE: "Image can't be opened — it may be damaged; replace the file",
    TOO_MANY_PAGES: "PDF has too many pages — upload only the pages of the bill",
    PDF_TOO_LONG: "PDF has too many pages even for a statement - upload it in parts",
    PDF_UNREADABLE: "PDF can't be opened — it may be damaged; replace the file",
    TABLE_UNREADABLE: "Spreadsheet can't be read as a table - export the statement again",
    TEXT_UNREADABLE: "Text file can't be read - save it again as plain text (UTF-8)",
    TEXT_TOO_LONG: "Text file is too long for a bill - keep only the bill's text",
}
# A bill of 30 pages is about 100,000 characters.
TEXT_MAX_CHARS = 200_000
# The user is then asked for the password (S-24.3).
PASSWORD_PROTECTED = "Password protected. Enter its password to open it."  # noqa: S105

DIGITAL = "digital"
SCANNED = "scanned"

SCREENSHOT = "screenshot"

TEXT_CSS = "p { margin: 0; font-family: sans-serif; font-size: 10pt; line-height: 1.3; }"

# Neighbouring tiles of a tall image share this fraction of a tile's height.
TILE_OVERLAP = 0.10

# EXIF tags only a camera writes: Make and Model in the main IFD; exposure time, f-number, ISO,
# focal length and lens model in the Exif IFD. Screenshots carry none of them.
EXIF_IFD = 0x8769
CAMERA_TAGS = {0x010F, 0x0110}
CAMERA_EXIF_TAGS = {0x829A, 0x829D, 0x8827, 0x920A, 0xA434}
# Portrait widths of common phone screens (iPhone and Android), in pixels.
PHONE_SCREEN_WIDTHS = frozenset(
    {640, 720, 750, 828, 1080, 1125, 1170, 1179, 1206, 1242, 1260, 1284, 1290, 1320, 1440}
)
PHONE_MIN_RATIO = 1.7  # height ÷ width of a portrait phone screen (16:9 is 1.78)
# Where phones label a screenshot: iOS writes "Screenshot" in both, also after a crop or markup.
IMAGE_DESCRIPTION = 0x010E
USER_COMMENT = 0x9286  # in the EXIF IFD; 8 bytes of character code, then the text
SCREENSHOT_LABEL = b"screenshot"


class Rejected(Exception):
    """A file the pipeline refuses. `code` is one of `REASONS`; `page_no` the page, if known."""

    def __init__(self, code: str, page_no: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.page_no = page_no


class ImageRejected(Rejected):
    """An image the pipeline refuses."""


class PdfRejected(Rejected):
    """A PDF the pipeline refuses."""


class TextRejected(Rejected):
    """A text file the pipeline refuses."""


class PdfLocked(Exception):
    """A PDF that can't be opened without a password."""


@dataclass(frozen=True)
class PageImage:
    data: bytes
    ext: str
    mime: str
    width: int
    height: int
    text: str | None = None  # a PDF page's text layer
    pdf_kind: str | None = None  # a PDF page: DIGITAL or SCANNED
    source_kind: str | None = None  # SCREENSHOT, or None when not known
    markdown: str | None = None  # a digital PDF page as markdown (S-34.24)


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


def tile_spans(width: int, height: int, *, max_ratio: float) -> list[tuple[int, int]]:
    """The (top, bottom) rows of each tile of an image `width` by `height`. One span, the whole
    image, unless height ÷ width is over `max_ratio`; then the fewest equal tiles of at most
    `max_ratio` each, neighbours overlapping by `TILE_OVERLAP` of a tile's height."""
    if width <= 0 or height <= width * max_ratio:
        return [(0, height)]
    # n tiles of height t with overlap o·t cover t·(n - (n-1)·o) rows; t may be at most w·r.
    count = math.ceil((height / (width * max_ratio) - TILE_OVERLAP) / (1 - TILE_OVERLAP))
    tile = math.ceil(height / (count - (count - 1) * TILE_OVERLAP))
    step = (height - tile) / (count - 1)
    # The last top is height - tile exactly, so every tile is the same height and the last one
    # ends at the bottom.
    return [(top, top + tile) for top in (round(i * step) for i in range(count))]


def _has_camera_exif(image: Image.Image) -> bool:
    exif = image.getexif()
    if CAMERA_TAGS & exif.keys():
        return True
    return bool(CAMERA_EXIF_TAGS & exif.get_ifd(EXIF_IFD).keys())


def _labelled_screenshot(image: Image.Image) -> bool:
    """The phone labelled it a screenshot in its EXIF description or user comment."""
    exif = image.getexif()
    for value in (exif.get(IMAGE_DESCRIPTION), exif.get_ifd(EXIF_IFD).get(USER_COMMENT)):
        raw = value.encode("utf-8", "ignore") if isinstance(value, str) else value
        if isinstance(raw, bytes) and SCREENSHOT_LABEL in raw.lower():
            return True
    return False


def is_screenshot(image: Image.Image, source_format: str | None, width: int, height: int) -> bool:
    """No camera EXIF data, and a PNG, a phone screen's size (`width` by `height` upright), or
    labelled a screenshot by the phone (a cropped iPhone screenshot saved as JPEG)."""
    if _has_camera_exif(image):
        return False
    phone_sized = width in PHONE_SCREEN_WIDTHS and height >= width * PHONE_MIN_RATIO
    return source_format == "PNG" or phone_sized or _labelled_screenshot(image)


def prepare_image(
    data: bytes, *, max_long_edge: int, max_pixels: int, jpeg_quality: int, tile_ratio: float
) -> list[PageImage]:
    """The page images, in order, from an uploaded image's bytes: one, or one per tile of a very
    tall image. Raises `ImageRejected`."""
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
    source_kind = (
        SCREENSHOT if is_screenshot(image, source_format, upright.width, upright.height) else None
    )
    extra = {"icc_profile": icc_profile} if icc_profile else {}

    pages: list[PageImage] = []
    for top, bottom in tile_spans(upright.width, upright.height, max_ratio=tile_ratio):
        tile = upright.crop((0, top, upright.width, bottom))
        tile.thumbnail((max_long_edge, max_long_edge), Image.Resampling.LANCZOS)
        tile.info = {}  # drop EXIF, XMP and the rest so nothing is copied into the output
        out = io.BytesIO()
        if source_format == "PNG":
            tile.save(out, "PNG", **extra)
            ext, mime = "png", "image/png"
        else:
            tile.save(out, "JPEG", quality=jpeg_quality, **extra)
            ext, mime = "jpg", "image/jpeg"
        pages.append(
            PageImage(out.getvalue(), ext, mime, tile.width, tile.height, source_kind=source_kind)
        )
    return pages


def _page_text(page: pymupdf.Page) -> str | None:
    """The page's text layer in reading order, or None when it has none. NUL characters are
    dropped: PostgreSQL text can't hold them."""
    text = page.get_text("text", sort=True).replace("\x00", "").strip()
    return text or None


def _render(page: pymupdf.Page, *, dpi: int, max_pixels: int) -> pymupdf.Pixmap:
    """The page as an RGB pixmap at `dpi`, or at fewer pixels when that would pass `max_pixels`."""
    zoom = dpi / 72
    pixels = page.rect.width * zoom * page.rect.height * zoom
    if pixels > max_pixels:
        zoom *= math.sqrt(max_pixels / pixels)
    return page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csRGB, alpha=False)


def prepare_pdf(
    data: bytes,
    *,
    dpi: int,
    max_pages: int,
    max_pixels: int,
    text_min_chars: int,
    jpeg_quality: int,
    unlock: Callable[[pymupdf.Document], bool] | None = None,
) -> list[PageImage]:
    """One page image, with its text, per page of a PDF. A PDF that needs a password is handed
    to `unlock`, which opens it with `authenticate` and says whether it could. Raises `PdfLocked`
    (no `unlock`, or it couldn't) or `PdfRejected`."""
    try:
        pdf = pymupdf.open(stream=data, filetype="pdf")
    except (RuntimeError, ValueError):  # pymupdf's FileDataError and EmptyFileError among them
        raise PdfRejected(PDF_UNREADABLE) from None
    with pdf:
        # An owner-only password (no user password) opens without one.
        if pdf.needs_pass and (unlock is None or not unlock(pdf)):
            raise PdfLocked
        if pdf.page_count == 0:
            raise PdfRejected(PDF_UNREADABLE)
        if pdf.page_count > max_pages:
            raise PdfRejected(PDF_TOO_LONG)
        pages: list[PageImage] = []
        try:
            for page_index in range(pdf.page_count):
                page = pdf.load_page(page_index)
                text = _page_text(page)
                characters = len("".join(text.split())) if text else 0
                kind = DIGITAL if characters >= text_min_chars else SCANNED
                pixmap = _render(page, dpi=dpi, max_pixels=max_pixels)
                markdown = page_markdown(page) if kind == DIGITAL else None
                if kind == DIGITAL:
                    image, ext, mime = pixmap.tobytes("png"), "png", "image/png"
                else:
                    image = pixmap.tobytes("jpg", jpg_quality=jpeg_quality)
                    ext, mime = "jpg", "image/jpeg"
                pages.append(
                    PageImage(
                        image, ext, mime, pixmap.width, pixmap.height, text, kind, markdown=markdown
                    )
                )
        except (RuntimeError, ValueError):  # a damaged page; the error text can quote the file
            raise PdfRejected(PDF_UNREADABLE) from None
    return pages


def text_pdf(text: str) -> bytes:
    """`text` laid out as an A4 PDF, one paragraph per line so its lines stay apart; long lines
    wrap. HTML layout is used for its fallback fonts: the base PDF fonts have no ₹."""
    lines = "".join(f"<p>{html.escape(line.strip()) or '&#160;'}</p>" for line in text.splitlines())
    story = pymupdf.Story(html=lines, user_css=TEXT_CSS)
    page = pymupdf.paper_rect("a4")
    body = pymupdf.Rect(40, 40, page.width - 40, page.height - 40)
    out = io.BytesIO()
    writer = pymupdf.DocumentWriter(out)
    more = True
    while more:
        device = writer.begin_page(page)
        more, _ = story.place(body)
        story.draw(device)
        writer.end_page()
    writer.close()
    return out.getvalue()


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


def _keeps_copied_pages(db: Session, document: Document) -> bool:
    """`document` is a part with no file of its own (see `preprocess_document`)."""
    if document.split_from is None or document.original_key is not None:
        return False
    own = document_prefix(document.user_id, document.id) + "/"
    return not any(key.startswith(own) for key in _sources(db, document))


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
                source_kind=page.source_kind,
                mime=page.mime,
                width=page.width,
                height=page.height,
                text=page.text,
                markdown=page.markdown,
                pdf_kind=page.pdf_kind,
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


def _image_pages(db: Session, storage: Storage, document: Document) -> list[tuple[str, PageImage]]:
    settings = get_settings()
    pages: list[tuple[str, PageImage]] = []
    for file_no, source in enumerate(_sources(db, document), start=1):
        try:
            images = prepare_image(
                _read(storage, source),
                max_long_edge=settings.image_max_long_edge,
                max_pixels=settings.image_max_pixels,
                jpeg_quality=settings.image_jpeg_quality,
                tile_ratio=settings.image_tile_ratio,
            )
        except ImageRejected as exc:
            raise ImageRejected(exc.code, page_no=file_no) from None
        pages.extend((source, image) for image in images)
    return pages


def _pdf_pages(db: Session, storage: Storage, document: Document) -> list[tuple[str, PageImage]]:
    if document.original_key is None:  # PDFs are never combined; nothing to render
        raise PdfRejected(PDF_UNREADABLE)
    settings = get_settings()
    pages = prepare_pdf(
        _read(storage, document.original_key),
        dpi=settings.pdf_render_dpi,
        max_pages=settings.statement_max_pages,
        max_pixels=settings.image_max_pixels,
        text_min_chars=settings.pdf_text_min_chars,
        jpeg_quality=settings.image_jpeg_quality,
        unlock=lambda pdf: unlock_with_saved_passwords(db, document, pdf),
    )
    return [(document.original_key, page) for page in pages]


def _text_pages(storage: Storage, document: Document) -> list[tuple[str, PageImage]]:
    """A text file's pages, drawn from its text (S-34.32)."""
    if document.original_key is None:
        raise TextRejected(TEXT_UNREADABLE)
    text = decode_text(_read(storage, document.original_key), final=True)
    if text is None or not text.strip():
        raise TextRejected(TEXT_UNREADABLE)
    if len(text) > TEXT_MAX_CHARS:
        raise TextRejected(TEXT_TOO_LONG)
    settings = get_settings()
    try:
        pages = prepare_pdf(
            text_pdf(text),
            dpi=settings.pdf_render_dpi,
            max_pages=settings.pdf_max_pages,
            max_pixels=settings.image_max_pixels,
            text_min_chars=settings.pdf_text_min_chars,
            jpeg_quality=settings.image_jpeg_quality,
        )
    except PdfRejected as exc:
        code = TEXT_TOO_LONG if exc.code == PDF_TOO_LONG else TEXT_UNREADABLE
        raise TextRejected(code) from None
    return [(document.original_key, page) for page in pages]


def _table_pages(storage: Storage, document: Document) -> list[tuple[str, PageImage]]:
    """A spreadsheet statement has no pages (S-25.4): it is only checked to read as a table."""
    if document.original_key is None:
        raise Rejected(TABLE_UNREADABLE)
    try:
        read_table(_read(storage, document.original_key), document.mime)
    except TableUnreadable as exc:
        log.info("preprocess: document %s is not a readable table (%s)", document.id, exc.code)
        raise Rejected(TABLE_UNREADABLE) from None
    return []


def preprocess_document(db: Session, document: Document, storage: Storage | None = None) -> None:
    """The preprocess stage's work for one document. A refused file makes the document `failed`,
    and a password-protected PDF `password_needed`, each with a reason the user can read; its
    pages are then left as uploaded.

    A part cut from an upload (S-34.11) or a receipt cropped from a page (S-34.12) keeps the pages
    copied from its original while it has no file of its own, so a retry goes on with them: its
    pages' sources are the original's whole files. Once the user replaces its file or a page, it is
    preprocessed from that like any upload."""
    storage = storage or get_storage()
    if _keeps_copied_pages(db, document):
        return
    try:
        if document.mime in TABLE_MIMES:
            pages = _table_pages(storage, document)
        elif document.mime == TEXT.mime:
            pages = _text_pages(storage, document)
        elif document.mime == PDF.mime:
            pages = _pdf_pages(db, storage, document)
        else:
            pages = _image_pages(db, storage, document)
    except PdfLocked:
        log.info("preprocess: document %s is password protected", document.id)
        document.rejection_reason = PASSWORD_PROTECTED
        transition(
            db,
            document,
            DocumentStatus.PASSWORD_NEEDED,
            {"stage": "preprocess", "reason": "password_protected"},
        )
        return
    except Rejected as exc:
        log.info("preprocess: document %s refused: %s", document.id, exc.code)
        document.rejection_reason = REASONS[exc.code]
        details: dict[str, object] = {
            "stage": "preprocess",
            "error": type(exc).__name__,
            "reason": exc.code,
        }
        if exc.page_no is not None:
            details["page_no"] = exc.page_no
        transition(db, document, DocumentStatus.FAILED, details)
        return
    _replace_pages(db, storage, document, pages)

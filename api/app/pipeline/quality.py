"""Local quality checks, without AI (S-6.1, architecture §4.1 stage 3).

Each page image is measured in grayscale, scaled so its longer side is at most
`MEASURE_LONG_EDGE` pixels, so the blur score doesn't depend on the photo's size:

- **blur:** variance of the Laplacian; low means few sharp edges;
- **brightness:** mean pixel value, 0 (black) to 255 (white);
- **contrast:** standard deviation of the pixel values;
- **size:** the shorter side of the stored page image, in pixels.

Each check is pass, borderline or fail against the `QUALITY_*` settings, with a reason code, in
this order: `too_small`, `too_dark`, `too_bright`, `blurry`. Low contrast counts as too dark when
the page is darker than mid-grey, else too bright. A very bright page that is still sharp and has
normal contrast (blur and contrast at or above their borderline values) is only borderline, not
failed: it is a clean white page, such as a scan saved as an image-only PDF, not glare, which
washes the text out. A page's grade is its worst check, and its
reason the first code at that grade. Lighting comes before blur because a dark or washed-out photo
also has weak edges: "add light" is the advice that helps, not "hold steady".

Screenshots and digital PDF pages are rendered, not photographed: they skip the blur and lighting
checks (a dark-mode screenshot is dark on purpose). Only their size is checked.

A scanned PDF page has no glare: one that is sharp and has some ink is only borderline when very
bright, even with a little less contrast than a photo needs (a sparse contract page). A light PDF
page with almost no ink (contrast below `QUALITY_BLANK_CONTRAST`, blur below the blur fail value)
is blank, such as the footer page a browser adds when it prints an email: it is skipped by the
blur and lighting checks when another page of the document isn't blank (S-34.14). A document
whose pages are all blank is still graded, and fails.

If any page fails, the document becomes `unclear_image`, with the failing pages recorded and a
short reason the user can act on. Borderline pages continue, flagged in `quality`. Running the
stage again overwrites the same fields, never adds rows.

A failed document also gets a notification (S-16.3). For a document combined from several photos it
says "Retake page N" and opens the Scan screen with that page's Retake button ready; for a single
file it opens the document, to replace it. While the same notification is still unread, running the
stage again doesn't add another.
"""

import logging
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import cv2
import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.documents.states import transition
from app.models import Document, DocumentPage, DocumentStatus, Notification
from app.notifications.service import notify
from app.pipeline.preprocess import DIGITAL, SCREENSHOT
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

# Pages are measured at this long edge at most, so blur scores are comparable across sizes.
MEASURE_LONG_EDGE = 1000

TOO_SMALL = "too_small"
BLURRY = "blurry"
TOO_DARK = "too_dark"
TOO_BRIGHT = "too_bright"
# In check order: the first failing code is the reason shown.
MESSAGES = {
    TOO_SMALL: "Too small — move closer or upload a larger image",
    TOO_DARK: "Too dark — add light and retake",
    TOO_BRIGHT: "Too bright — avoid glare and retake",
    BLURRY: "Too blurry — hold steady and retake",
}

BLUR_CHECK = "blur"
LIGHTING_CHECK = "lighting"


class Grade(StrEnum):
    PASS = "pass"  # noqa: S105 - a grade, not a password
    BORDERLINE = "borderline"
    FAIL = "fail"


RANK = {Grade.PASS: 0, Grade.BORDERLINE: 1, Grade.FAIL: 2}


class UnreadablePage(Exception):
    """A stored page image that can't be decoded."""


@dataclass(frozen=True)
class Metrics:
    blur: float
    brightness: float
    contrast: float
    short_edge: int


@dataclass(frozen=True)
class PageGrade:
    grade: Grade
    issues: dict[str, Grade]  # reason code → borderline or fail, in check order
    metrics: Metrics
    skipped: tuple[str, ...] = field(default=())
    blank: bool = False  # a blank PDF page, skipped by the blur and lighting checks

    @property
    def reason(self) -> str | None:
        """The first code at the page's grade, or None for a pass."""
        return next((code for code, g in self.issues.items() if g == self.grade), None)

    def as_json(self) -> dict[str, Any]:
        return {
            "grade": self.grade.value,
            "reason": self.reason,
            "issues": {code: g.value for code, g in self.issues.items()},
            "metrics": {
                "blur": round(self.metrics.blur, 1),
                "brightness": round(self.metrics.brightness, 1),
                "contrast": round(self.metrics.contrast, 1),
                "short_edge": self.metrics.short_edge,
            },
            "skipped": list(self.skipped),
            "blank": self.blank,
        }


def measure(data: bytes) -> Metrics:
    """The quality numbers of an encoded image. Raises `UnreadablePage`."""
    buffer = np.frombuffer(data, dtype=np.uint8)
    gray = cv2.imdecode(buffer, cv2.IMREAD_GRAYSCALE | cv2.IMREAD_IGNORE_ORIENTATION)
    if gray is None or gray.size == 0:
        raise UnreadablePage
    height, width = gray.shape[:2]
    scale = MEASURE_LONG_EDGE / max(width, height)
    if scale < 1:
        size = (max(1, round(width * scale)), max(1, round(height * scale)))
        gray = cv2.resize(gray, size, interpolation=cv2.INTER_AREA)
    mean, std = cv2.meanStdDev(gray)
    laplacian = cv2.Laplacian(gray, cv2.CV_64F)
    return Metrics(
        blur=float(laplacian.var()),
        brightness=float(mean[0][0]),
        contrast=float(std[0][0]),
        short_edge=min(width, height),
    )


def _below(value: float, fail: float, borderline: float) -> Grade | None:
    if value < fail:
        return Grade.FAIL
    if value < borderline:
        return Grade.BORDERLINE
    return None


def _above(value: float, fail: float, borderline: float) -> Grade | None:
    if value > fail:
        return Grade.FAIL
    if value > borderline:
        return Grade.BORDERLINE
    return None


def _worse(a: Grade | None, b: Grade | None) -> Grade | None:
    if a is None or b is None:
        return a or b
    return a if RANK[a] >= RANK[b] else b


def grade(
    metrics: Metrics, settings: Settings, *, rendered: bool = False, pdf_page: bool = False
) -> PageGrade:
    """Grade one page's metrics. `rendered` pages (screenshots, digital PDF pages) skip the blur
    and lighting checks. A `pdf_page` (scanned, as rendered ones skip it) can't have glare."""
    s = settings
    issues: dict[str, Grade] = {}

    def note(code: str, result: Grade | None) -> None:
        if result is not None:
            issues[code] = result

    note(
        TOO_SMALL,
        _below(metrics.short_edge, s.quality_min_short_edge_fail, s.quality_min_short_edge),
    )
    skipped: tuple[str, ...] = ()
    if rendered:
        skipped = (BLUR_CHECK, LIGHTING_CHECK)
    else:
        low_contrast = _below(
            metrics.contrast, s.quality_contrast_fail, s.quality_contrast_borderline
        )
        dark = _below(metrics.brightness, s.quality_dark_fail, s.quality_dark_borderline)
        bright = _above(metrics.brightness, s.quality_bright_fail, s.quality_bright_borderline)
        if bright == Grade.FAIL and (_is_crisp(metrics, s) or (pdf_page and _is_inked(metrics, s))):
            bright = Grade.BORDERLINE  # a clean white page, not glare
        if metrics.brightness < 128:
            dark = _worse(dark, low_contrast)
        else:
            bright = _worse(bright, low_contrast)
        note(TOO_DARK, dark)
        note(TOO_BRIGHT, bright)
        note(BLURRY, _below(metrics.blur, s.quality_blur_fail, s.quality_blur_borderline))

    worst = max(issues.values(), key=RANK.__getitem__, default=Grade.PASS)
    return PageGrade(worst, issues, metrics, skipped)


def _is_crisp(metrics: Metrics, s: Settings) -> bool:
    """Sharp, with normal contrast: the text is intact, whatever the page's brightness."""
    return metrics.blur >= s.quality_blur_borderline and (
        metrics.contrast >= s.quality_contrast_borderline
    )


def _is_inked(metrics: Metrics, s: Settings) -> bool:
    """Sharp, with some ink: a scanned PDF page that is only sparse, not washed out."""
    return metrics.blur >= s.quality_blur_borderline and metrics.contrast >= s.quality_contrast_fail


def is_blank(metrics: Metrics, s: Settings) -> bool:
    """A light page with almost no ink: hardly any spread of grey and no sharp edges."""
    return (
        metrics.brightness >= s.quality_bright_borderline
        and metrics.contrast < s.quality_blank_contrast
        and metrics.blur < s.quality_blur_fail
    )


@dataclass(frozen=True)
class PageToGrade:
    metrics: Metrics
    rendered: bool  # a screenshot or a digital PDF page
    pdf_page: bool  # any page of a PDF


def grade_pages(pages: list[PageToGrade], settings: Settings) -> list[PageGrade]:
    """Grade a document's pages. A blank PDF page passes, skipped by the blur and lighting checks,
    when another page of the document isn't blank; its size is still checked."""
    blank = [p.pdf_page and not p.rendered and is_blank(p.metrics, settings) for p in pages]
    skip_blank = not all(blank)
    grades: list[PageGrade] = []
    for page, is_blank_page in zip(pages, blank, strict=True):
        if skip_blank and is_blank_page:
            sized = grade(page.metrics, settings, rendered=True)
            grades.append(
                PageGrade(sized.grade, sized.issues, sized.metrics, sized.skipped, blank=True)
            )
        else:
            grades.append(
                grade(page.metrics, settings, rendered=page.rendered, pdf_page=page.pdf_page)
            )
    return grades


def is_rendered(page: DocumentPage) -> bool:
    return page.source_kind == SCREENSHOT or page.pdf_kind == DIGITAL


def rejection_message(code: str, failed_pages: list[int], page_count: int) -> str:
    """What the user reads, e.g. "Too blurry — hold steady and retake (pages 2, 3)"."""
    message = MESSAGES[code]
    if page_count > 1 and failed_pages:
        label = "page" if len(failed_pages) == 1 else "pages"
        message += f" ({label} {', '.join(map(str, failed_pages))})"
    return message


def quality_document(
    db: Session,
    document: Document,
    storage: Storage | None = None,
    settings: Settings | None = None,
) -> None:
    """The quality stage's work for one document: grade every page, record the results, and move
    the document to `unclear_image` if any page fails."""
    storage = storage or get_storage()
    settings = settings or get_settings()
    pages = db.scalars(
        select(DocumentPage)
        .where(DocumentPage.document_id == document.id)
        .order_by(DocumentPage.page_no)
    ).all()

    to_grade: list[PageToGrade] = []
    for page in pages:
        with storage.open(page.file_key) as handle:
            data = handle.read()
        to_grade.append(PageToGrade(measure(data), is_rendered(page), page.pdf_kind is not None))

    failed: list[tuple[int, PageGrade]] = []
    borderline: list[int] = []
    for page, result in zip(pages, grade_pages(to_grade, settings), strict=True):
        page.quality = result.as_json()
        if result.grade == Grade.FAIL:
            failed.append((page.page_no, result))
        elif result.grade == Grade.BORDERLINE:
            borderline.append(page.page_no)

    failed_pages = [page_no for page_no, _ in failed]
    reason = failed[0][1].reason if failed else None
    overall = Grade.FAIL if failed else Grade.BORDERLINE if borderline else Grade.PASS
    document.quality = {
        "grade": overall.value,
        "reason": reason,
        "failed_pages": failed_pages,
        "borderline_pages": borderline,
    }
    db.flush()
    if reason is None:
        return

    log.info("quality: document %s unclear: %s pages=%s", document.id, reason, failed_pages)
    document.rejection_reason = rejection_message(reason, failed_pages, len(pages))
    transition(
        db,
        document,
        DocumentStatus.UNCLEAR_IMAGE,
        {"stage": "quality", "reason": reason, "failed_pages": failed_pages},
    )
    notify_unclear(
        db, document, failed_pages, combined=document.original_key is None and len(pages) > 1
    )


UNCLEAR_NOTIFICATION = "unclear_image"


def unclear_notice(
    document_id: uuid.UUID, failed_pages: list[int], *, combined: bool, title: str | None = None
) -> tuple[str, str]:
    """The title and link of the notification for a document that failed the check: "Retake page
    N" opening the Scan screen at that page for a combined document, otherwise the document (with
    `title`, or "Photo unclear — retake it")."""
    link = f"/scan?document={document_id}"
    if combined and failed_pages:
        label = "page" if len(failed_pages) == 1 else "pages"
        retake = f"Retake {label} {', '.join(map(str, failed_pages))}"
        return retake, f"{link}&retake={failed_pages[0]}"
    return title or "Photo unclear — retake it", link


def notify_unclear(
    db: Session,
    document: Document,
    failed_pages: list[int],
    *,
    combined: bool,
    title: str | None = None,
) -> None:
    """Tell the user the document needs a new photo, unless the same notice is still unread.
    Triage uses it too, for a screenshot without a total (S-18.1)."""
    title, link = unclear_notice(document.id, failed_pages, combined=combined, title=title)
    unread = db.scalar(
        select(Notification.id).where(
            Notification.user_id == document.user_id,
            Notification.type == UNCLEAR_NOTIFICATION,
            Notification.link == link,
            Notification.read_at.is_(None),
        )
    )
    if unread is None:
        notify(
            db,
            document.user_id,
            title,
            body=document.rejection_reason,
            link=link,
            type=UNCLEAR_NOTIFICATION,
        )

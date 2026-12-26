"""Cropping several receipts out of one photo or page (S-34.12, architecture §4.1).

Several receipts photographed together on a table, or printed on one page, are each read on their
own: every receipt's box is cropped out of the page, deskewed, and becomes a part of its own
(`app.documents.splitting.crop_document`), triaged, read and counted like any upload.

**Finding the boxes.** The paper outlines are found with OpenCV (`detect_boxes`): paper is
lighter than the table it lies on, so an Otsu threshold of the blurred page, closed so the printed
text joins its paper, leaves one blob per receipt. Blobs of 3-90% of the page that fill most of
their rotated rectangle are receipts. `choose_boxes` uses those outlines when their count is the
one triage gave; otherwise the boxes triage drew (`receipt_boxes`, triage v5) when they are as many
and don't overlap. With neither, or when a crop fails the quality gate, nothing is cropped: the
document waits in `needs_review` for its user to mark the receipts ("Mark the receipts"), with
the boxes found so far proposed.

**Boxes** are in thousandths of the page's width and height, so they don't depend on the stored
image's size. A box found from an outline also has the paper's rotated `corners`, which are
warped to an upright rectangle (the deskew). A box drawn by the user or by triage is cut with a
small margin and deskewed by the paper's outline inside it, when one is clearly there.

Nothing here reads or logs a page's content; only box coordinates and counts are logged.
"""

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from app.config import Settings, get_settings
from app.pipeline.quality import Grade, PageGrade, grade, measure

log = logging.getLogger(__name__)

SCALE = 1000  # box coordinates are in thousandths of the page

# Outline detection runs on the page shrunk to this long edge.
DETECT_LONG_EDGE = 1000
# A receipt's blob: its share of the page, and how much of its rotated rectangle it fills.
MIN_AREA = 0.03
MAX_AREA = 0.90
MIN_FILL = 0.80
# Margin around a box drawn by hand or by triage, in thousandths of the page.
MARGIN = 10
# Boxes overlapping more than this (intersection over union) are not two receipts.
MAX_OVERLAP = 0.2
# The smallest box a user may draw: its share of the page.
MIN_BOX_AREA = 0.01
# A drawn box is deskewed only when the paper inside it fills this much of it, and is tilted
# by at most MAX_TILT degrees (more is more likely a wrong outline than a tilted receipt).
DESKEW_MIN_AREA = 0.40
MAX_TILT = 20.0
JPEG_QUALITY = 90

Point = tuple[int, int]


@dataclass(frozen=True)
class Box:
    """One receipt's box on a page, in thousandths of the page's width and height."""

    left: int
    top: int
    right: int
    bottom: int
    # The paper's rotated corners (top-left, top-right, bottom-right, bottom-left), when found.
    corners: tuple[Point, Point, Point, Point] | None = None

    @property
    def key(self) -> str:
        """What tells two boxes apart: the same box gives the same part."""
        return f"{self.left},{self.top},{self.right},{self.bottom}"

    @property
    def area(self) -> float:
        """Its share of the page."""
        return (self.right - self.left) * (self.bottom - self.top) / (SCALE * SCALE)

    def as_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "left": self.left,
            "top": self.top,
            "right": self.right,
            "bottom": self.bottom,
        }
        if self.corners is not None:
            out["corners"] = [list(p) for p in self.corners]
        return out

    @classmethod
    def from_json(cls, value: Any) -> "Box | None":
        """A box from stored or model JSON; None when it doesn't make a box on the page."""
        if not isinstance(value, dict):
            return None
        try:
            left, top, right, bottom = (int(value[k]) for k in ("left", "top", "right", "bottom"))
        except (KeyError, TypeError, ValueError):
            return None
        left, right = sorted((_clamp(left), _clamp(right)))
        top, bottom = sorted((_clamp(top), _clamp(bottom)))
        if right - left < 1 or bottom - top < 1:
            return None
        corners = _corners(value.get("corners"))
        return cls(left, top, right, bottom, corners)


def _clamp(value: int) -> int:
    return min(max(value, 0), SCALE)


def _corners(value: Any) -> tuple[Point, Point, Point, Point] | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    try:
        points = [(_clamp(int(p[0])), _clamp(int(p[1]))) for p in value]
    except (TypeError, ValueError, IndexError):
        return None
    return (points[0], points[1], points[2], points[3])


def ordered(boxes: Iterable[Box]) -> list[Box]:
    """Boxes in reading order: by rows from the top, and left to right in a row. A box is in the
    row of the boxes before it when its middle is level with the first of them."""
    rows: list[list[Box]] = []
    for box in sorted(boxes, key=lambda b: (b.top, b.left)):
        middle = (box.top + box.bottom) / 2
        if rows and rows[-1][0].top <= middle <= rows[-1][0].bottom:
            rows[-1].append(box)
        else:
            rows.append([box])
    return [box for row in rows for box in sorted(row, key=lambda b: b.left)]


def overlap(a: Box, b: Box) -> float:
    """Intersection over union of two boxes."""
    width = min(a.right, b.right) - max(a.left, b.left)
    height = min(a.bottom, b.bottom) - max(a.top, b.top)
    if width <= 0 or height <= 0:
        return 0.0
    inter = width * height
    union = (a.right - a.left) * (a.bottom - a.top) + (b.right - b.left) * (b.bottom - b.top)
    return inter / (union - inter)


def any_overlap(boxes: Sequence[Box]) -> bool:
    return any(overlap(a, b) > MAX_OVERLAP for i, a in enumerate(boxes) for b in boxes[i + 1 :])


# --- Finding the paper outlines ---


def decode(data: bytes) -> np.ndarray:
    """A page image as a BGR array. Raises ValueError when it can't be read."""
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None or image.size == 0:
        raise ValueError("unreadable page image")
    return image


def _paper_mask(image: np.ndarray) -> np.ndarray | None:
    """Where the paper is, at DETECT_LONG_EDGE at most; None when the page has no darker
    background around lighter paper (a white page, a single receipt filling the photo)."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    height, width = gray.shape[:2]
    scale = min(1.0, DETECT_LONG_EDGE / max(width, height))
    if scale < 1:
        gray = cv2.resize(
            gray, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA
        )
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    _, mask = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    border = np.concatenate([mask[0], mask[-1], mask[:, 0], mask[:, -1]])
    if float(np.mean(border > 0)) > 0.5:
        return None  # the edges of the page are as light as paper: no table around it
    side = max(3, round(max(mask.shape) * 0.02)) | 1
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (side, side))
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    opened: np.ndarray = cv2.morphologyEx(closed, cv2.MORPH_OPEN, kernel)
    return opened


def _order_corners(points: np.ndarray) -> np.ndarray:
    """Four corners as top-left, top-right, bottom-right, bottom-left: the order that turns the
    paper the least (by under 45°), so an upright receipt stays upright."""
    sums = points.sum(axis=1)
    diffs = np.diff(points, axis=1).ravel()
    return np.array(
        [
            points[np.argmin(sums)],
            points[np.argmin(diffs)],
            points[np.argmax(sums)],
            points[np.argmax(diffs)],
        ],
        dtype=np.float32,
    )


def _outlines(
    mask: np.ndarray, *, min_area: float, max_area: float
) -> list[tuple[np.ndarray, float]]:
    """The rotated rectangles of the paper blobs in `mask`, as (corners in pixels, tilt)."""
    height, width = mask.shape[:2]
    page = float(width * height)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    found: list[tuple[np.ndarray, float]] = []
    for contour in contours:
        area = cv2.contourArea(contour)
        if not min_area * page <= area <= max_area * page:
            continue
        rect = cv2.minAreaRect(contour)
        (rw, rh) = rect[1]
        if rw * rh <= 0 or area / (rw * rh) < MIN_FILL:
            continue
        corners = _order_corners(cv2.boxPoints(rect))
        top = corners[1] - corners[0]
        tilt = float(np.degrees(np.arctan2(top[1], top[0])))
        found.append((corners, tilt))
    return found


def detect_boxes(image: np.ndarray) -> list[Box]:
    """The receipts' boxes found from their paper outlines, in reading order."""
    mask = _paper_mask(image)
    if mask is None:
        return []
    height, width = mask.shape[:2]
    boxes = []
    for corners, _ in _outlines(mask, min_area=MIN_AREA, max_area=MAX_AREA):
        xs = corners[:, 0] / width * SCALE
        ys = corners[:, 1] / height * SCALE
        points = [(_clamp(round(x)), _clamp(round(y))) for x, y in zip(xs, ys, strict=True)]
        boxes.append(
            Box(
                left=_clamp(int(np.floor(xs.min()))),
                top=_clamp(int(np.floor(ys.min()))),
                right=_clamp(int(np.ceil(xs.max()))),
                bottom=_clamp(int(np.ceil(ys.max()))),
                corners=(points[0], points[1], points[2], points[3]),
            )
        )
    return ordered(boxes)


def model_boxes(result: dict[str, Any], page_no: int = 1) -> list[Box]:
    """The boxes triage drew on page `page_no` (triage v5), in reading order."""
    boxes = []
    for value in result.get("receipt_boxes") or []:
        if isinstance(value, dict) and value.get("page", 1) == page_no:
            box = Box.from_json({k: v for k, v in value.items() if k != "corners"})
            if box is not None:
                boxes.append(box)
    return ordered(boxes)


def choose_boxes(detected: Sequence[Box], drawn: Sequence[Box], expected: int) -> list[Box] | None:
    """The boxes to crop: the outlines when as many as triage counted, else triage's own boxes
    when as many and apart; None when neither will do."""
    if expected < 2:
        return None
    if len(detected) == expected and not any_overlap(detected):
        return list(detected)
    if len(drawn) == expected and not any_overlap(drawn):
        return list(drawn)
    return None


# --- Cropping ---


@dataclass(frozen=True)
class Crop:
    box: Box
    data: bytes  # JPEG
    width: int
    height: int
    grade: PageGrade


def _warp(image: np.ndarray, corners: np.ndarray) -> np.ndarray:
    """The quadrilateral `corners` (pixels, ordered) warped to an upright rectangle."""
    tl, tr, br, bl = corners
    width = round(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))
    height = round(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
    target = np.array(
        [[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], dtype=np.float32
    )
    matrix = cv2.getPerspectiveTransform(corners.astype(np.float32), target)
    warped: np.ndarray = cv2.warpPerspective(
        image, matrix, (max(width, 1), max(height, 1)), flags=cv2.INTER_CUBIC
    )
    return warped


def _deskew(crop: np.ndarray) -> np.ndarray:
    """A cut-out box straightened by the paper's outline inside it, when one clearly is."""
    mask = _paper_mask(crop)
    if mask is None:
        return crop
    outlines = _outlines(mask, min_area=DESKEW_MIN_AREA, max_area=1.0)
    if len(outlines) != 1:
        return crop
    corners, tilt = outlines[0]
    if abs(tilt) > MAX_TILT:
        return crop
    height, width = crop.shape[:2]
    scale_x = width / mask.shape[1]
    scale_y = height / mask.shape[0]
    return _warp(crop, corners * np.array([scale_x, scale_y], dtype=np.float32))


def cut(image: np.ndarray, box: Box) -> np.ndarray:
    """The receipt in `box`, upright."""
    height, width = image.shape[:2]
    if box.corners is not None:
        corners = np.array(
            [(x / SCALE * width, y / SCALE * height) for x, y in box.corners], dtype=np.float32
        )
        return _warp(image, corners)
    left = max(0, round((box.left - MARGIN) / SCALE * width))
    top = max(0, round((box.top - MARGIN) / SCALE * height))
    right = min(width, round((box.right + MARGIN) / SCALE * width))
    bottom = min(height, round((box.bottom + MARGIN) / SCALE * height))
    return _deskew(image[top:bottom, left:right])


def crop(
    image: np.ndarray,
    boxes: Sequence[Box],
    *,
    rendered: bool = False,
    settings: Settings | None = None,
) -> list[Crop]:
    """Each box cut, deskewed, encoded and graded by the quality gate's rules."""
    settings = settings or get_settings()
    crops = []
    for box in boxes:
        piece = cut(image, box)
        ok, encoded = cv2.imencode(".jpg", piece, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
        if not ok:
            raise ValueError("could not encode a crop")
        data = encoded.tobytes()
        height, width = piece.shape[:2]
        crops.append(
            Crop(box, data, width, height, grade(measure(data), settings, rendered=rendered))
        )
    return crops


def failing(crops: Sequence[Crop]) -> tuple[int, str] | None:
    """The first crop that fails the quality gate, counted from 1, with its reason code."""
    for n, piece in enumerate(crops, start=1):
        if piece.grade.grade == Grade.FAIL:
            return n, piece.grade.reason or "unreadable"
    return None

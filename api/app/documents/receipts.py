"""Several receipts in one photo or on one page: crop each, or let the user mark them (S-34.12).

Triage counts the receipts on a page. When a one-page document (an upload, or a page part cut by
S-34.11) holds more than one, `crop_receipts` finds their boxes (`app.documents.cropping`) and
crops each into a part (`app.documents.splitting.crop_document`). When the boxes can't be told,
or a crop fails the quality gate, nothing is cropped: the document waits in `needs_review` with
"Mark the receipts", the boxes found so far proposed in `receipt_boxes`.

`mark_receipts` is the user's answer: boxes drawn on the page, cropped the same way. Marking again
replaces the crops whose box changed and keeps the others. A crop is never cropped again: when its
own triage still counts several receipts, it waits for its original's receipts to be marked
again (`mark_target`).
"""

import logging
import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.documents.cropping import (
    MIN_BOX_AREA,
    Box,
    any_overlap,
    choose_boxes,
    crop,
    decode,
    detect_boxes,
    failing,
    model_boxes,
    ordered,
)
from app.documents.splitting import crop_document, is_crop, parts_of
from app.models import Document, DocumentPage, DocumentStatus
from app.pipeline.quality import BLURRY, TOO_BRIGHT, TOO_DARK, TOO_SMALL, is_rendered
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

S = DocumentStatus

MARK_RECEIPTS = "Several receipts here. Mark each one to read it on its own"
# Several receipts on pages that weren't cut apart (rare: the tiles of one tall screenshot).
SEVERAL_ACROSS_PAGES = "Several receipts across these pages. Upload each one on its own"

MAX_BOXES = 20
TOO = {TOO_SMALL: "too small", BLURRY: "too blurry", TOO_DARK: "too dark", TOO_BRIGHT: "too bright"}


class MarkError(ValueError):
    """Boxes that can't be cropped; the message is shown to the user."""


class CantMark(Exception):
    """The document's receipts can't be marked (any more): its status moved, or it isn't one."""


def _page(db: Session, document: Document) -> DocumentPage:
    page = db.scalar(
        select(DocumentPage).where(
            DocumentPage.document_id == document.id, DocumentPage.page_no == 1
        )
    )
    if page is None:
        raise CantMark
    return page


def _image(storage: Storage, page: DocumentPage) -> Any:
    with storage.open(page.file_key) as handle:
        return decode(handle.read())


def croppable(document: Document) -> bool:
    """A one-page document that isn't a crop: its receipts can be cropped."""
    return document.page_count == 1 and not is_crop(document)


def _split_by_crops(db: Session, document: Document) -> bool:
    parts = parts_of(db, document.id)
    return bool(parts) and all(is_crop(p) for p in parts)


def mark_target(db: Session, document: Document) -> uuid.UUID | None:
    """The document whose receipts the user can mark from this one: itself while it waits for
    them, or once cropped; its original, for a crop that still holds several. None otherwise."""
    waiting = document.status == S.NEEDS_REVIEW and document.rejection_reason == MARK_RECEIPTS
    if is_crop(document):
        return document.split_from if waiting else None
    if not croppable(document):
        return None
    if waiting or (document.status == S.SPLIT and _split_by_crops(db, document)):
        return document.id
    return None


def proposed_boxes(db: Session, document: Document) -> list[Box]:
    """The boxes the editor starts with: the crops' boxes once cropped, else those proposed."""
    if document.status == S.SPLIT:
        return [
            box
            for p in parts_of(db, document.id)
            if (box := Box.from_json(p.split_box)) is not None
        ]
    return ordered(
        box for value in document.receipt_boxes or [] if (box := Box.from_json(value)) is not None
    )


def crop_receipts(
    db: Session, document: Document, result: dict[str, Any], storage: Storage | None = None
) -> bool:
    """Crop the receipts triage counted on a one-page document (see the module doc). True when it
    was cropped (it is `split`); False when they wait to be marked, with the boxes proposed."""
    storage = storage or get_storage()
    page = _page(db, document)
    image = _image(storage, page)
    detected = detect_boxes(image)
    drawn = model_boxes(result)
    expected = int(result.get("receipts_in_image") or 0)
    boxes = choose_boxes(detected, drawn, expected)
    if boxes is not None:
        crops = crop(image, boxes, rendered=is_rendered(page))
        bad = failing(crops)
        if bad is None:
            crop_document(db, document, page, crops, storage)
            return True
        log.info("crop: document %s receipt %d fails the quality gate", document.id, bad[0])
    log.info(
        "crop: document %s needs its receipts marked (expected %d, outlines %d, triage boxes %d)",
        document.id,
        expected,
        len(detected),
        len(drawn),
    )
    proposals = boxes or (detected if len(detected) >= len(drawn) else drawn)
    document.receipt_boxes = [b.as_json() for b in proposals]
    return False


def check_boxes(boxes: Sequence[Box]) -> None:
    """Raise `MarkError` for boxes that can't be cropped."""
    if not 1 <= len(boxes) <= MAX_BOXES:
        raise MarkError(f"Mark between 1 and {MAX_BOXES} receipts")
    for n, box in enumerate(boxes, start=1):
        if box.area < MIN_BOX_AREA:
            raise MarkError(f"Receipt {n} is too small. Draw its box around the whole receipt")
    if any_overlap(boxes):
        raise MarkError("Two boxes overlap. Draw one box per receipt")


def mark_receipts(
    db: Session, document: Document, boxes: Sequence[Box], storage: Storage | None = None
) -> tuple[list[Document], list[str]]:
    """Crop the receipts the user marked on `document` (see the module doc). Returns its parts,
    and the storage prefixes of the crops replaced, to delete after the commit. Raises
    `CantMark` or `MarkError`; changes nothing then."""
    storage = storage or get_storage()
    if mark_target(db, document) != document.id:
        raise CantMark
    boxes = ordered(boxes)
    check_boxes(boxes)
    page = _page(db, document)
    crops = crop(_image(storage, page), boxes, rendered=is_rendered(page))
    bad = failing(crops)
    if bad is not None:
        n, code = bad
        raise MarkError(f"Receipt {n} is {TOO.get(code, 'too unclear')} to read. Mark it again")
    return crop_document(db, document, page, crops, storage)

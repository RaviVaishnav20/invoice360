"""Splitting a document whose pages hold several bills, one document per bill (S-34.11, §4.1).

A PDF or a phone scan can hold several invoices one after another: a noon order comes with one
tax invoice per item, each on its own page with its own invoice number. An invoice belongs to
exactly one document (`uq_invoices_document_id`), so such a document is cut into parts instead of
being read as one invoice.

Triage (v4) gives each bill's pages (`bills`). `part_ranges` turns them into the parts: the
distinct pages a bill starts on are the cuts, and each part runs from one cut to the page before
the next (pages before the first cut join the first part). So bills on pages 1-2, 3 and 4-6 make
three parts; one bill over three pages makes one part (no split); two receipts on one page make
that page one part, which its own triage then sends to `needs_review` (S-34.12 crops it later).

`split_document` makes each part a new document in the same batch, holding copies of its pages
(under the part's own files, like a merge, so a part never points into another document's files)
and starting at `quality`: its pages were checked as the original's. The original becomes `split`,
is never counted, and points at nothing; each part points at it (`split_from`) with the pages it
holds. After the commit, the pipeline queues triage for each part (`queue_parts`), so each part is
sorted, read, validated and enriched on its own. A part is never split again.

A part's id comes from the original's id and its first page, and the same pages make one part only
(a unique index), so running the split again never adds parts and writes the same files. A part's
hash is made from the original's and its pages, never the bytes of a file, so an exact re-upload
of the original is still caught as a re-upload of the original.
"""

import hashlib
import io
import logging
import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.documents.keys import page_key
from app.documents.states import record_initial, transition
from app.models import Document, DocumentPage, DocumentStatus
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

S = DocumentStatus

PageRange = tuple[int, int]  # first and last page, counted from 1


def part_ranges(bills: Iterable[dict[str, Any]], page_count: int) -> list[PageRange]:
    """The parts a document of `page_count` pages is cut into, from triage's `bills`, in page
    order. One part covering every page when there is nothing to cut."""
    if page_count < 1:
        return []
    starts: set[int] = set()
    for bill in bills:
        try:
            first = int(bill["first_page"])
        except (KeyError, TypeError, ValueError):
            continue
        starts.add(min(max(first, 1), page_count))
    cuts = sorted(starts)[1:]  # the first bill starts the first part, from page 1
    firsts = [1, *cuts]
    lasts = [cut - 1 for cut in cuts] + [page_count]
    return list(zip(firsts, lasts, strict=True))


def part_id(original_id: uuid.UUID, first_page: int) -> uuid.UUID:
    """The id of the part of `original_id` starting at `first_page`: the same on every run."""
    return uuid.uuid5(original_id, f"split:{first_page}")


def part_sha256(original: Document, pages: PageRange) -> str:
    """A part's hash: never the hash of an uploaded file's bytes."""
    return hashlib.sha256(f"{original.sha256}:{pages[0]}-{pages[1]}".encode("ascii")).hexdigest()


def parts_of(db: Session, original_id: uuid.UUID) -> list[Document]:
    """The parts cut from a document, in page order."""
    return list(
        db.scalars(
            select(Document)
            .where(Document.split_from == original_id)
            .order_by(Document.split_first_page)
        )
    )


def _copy_pages(
    db: Session, storage: Storage, part: Document, pages: Sequence[DocumentPage]
) -> None:
    for page_no, page in enumerate(pages, start=1):
        ext = page.file_key.rsplit(".", 1)[-1]
        key = page_key(part.user_id, part.id, page_no, ext)
        with storage.open(page.file_key) as handle:
            storage.save(key, io.BytesIO(handle.read()))
        db.add(
            DocumentPage(
                user_id=part.user_id,
                document_id=part.id,
                page_no=page_no,
                file_key=key,
                source_key=page.source_key,
                mime=page.mime,
                width=page.width,
                height=page.height,
                source_kind=page.source_kind,
                text=page.text,
                pdf_kind=page.pdf_kind,
                quality=page.quality,
            )
        )


def split_document(
    db: Session,
    original: Document,
    ranges: Sequence[PageRange],
    pages: Sequence[DocumentPage],
    storage: Storage | None = None,
) -> list[Document]:
    """Cut `original` (in `triage`) into one part per range and move it to `split` (see the module
    doc). `pages` are its pages in page order. Parts that already exist are kept as they are."""
    storage = storage or get_storage()
    if original.status == S.SPLIT:
        return parts_of(db, original.id)  # split already: its parts stay as they are
    existing = {p.split_first_page: p for p in parts_of(db, original.id)}
    parts: list[Document] = []
    for first, last in ranges:
        part = existing.get(first)
        if part is None:
            part = Document(
                id=part_id(original.id, first),
                user_id=original.user_id,
                batch_id=original.batch_id,
                source_channel=original.source_channel,
                original_filename=original.original_filename,
                mime=original.mime,
                size_bytes=0,
                sha256=part_sha256(original, (first, last)),
                original_key=None,
                page_count=last - first + 1,
                status=S.QUALITY,
                llm_override=original.llm_override,
                connected_account_id=original.connected_account_id,
                source_email=original.source_email,
                split_from=original.id,
                split_first_page=first,
                split_last_page=last,
            )
            db.add(part)
            db.flush()
            _copy_pages(db, storage, part, pages[first - 1 : last])
            record_initial(db, part, {"stage": "triage", "split_from": str(original.id)})
        parts.append(part)
    original.rejection_reason = None
    transition(
        db,
        original,
        S.SPLIT,
        {
            "stage": "triage",
            "parts": [
                {"id": str(p.id), "first_page": p.split_first_page, "last_page": p.split_last_page}
                for p in parts
            ],
        },
    )
    db.flush()
    log.info("split: document %s into %d parts", original.id, len(parts))
    return parts


def queue_parts(user_id: uuid.UUID, part_ids: Iterable[uuid.UUID]) -> None:
    """Queue triage for each part, after the split is committed. Never fails: a part not queued
    stays `quality`, and a retry queues it again."""
    from app.pipeline.tasks import queue_stage  # the pipeline calls this module

    for document_id in part_ids:
        try:
            queue_stage("triage", str(user_id), str(document_id))
        except Exception:
            log.exception("split: could not queue part %s", document_id)

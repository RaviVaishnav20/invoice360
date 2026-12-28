"""Merging documents of a batch that hold pages of one invoice, and splitting them (S-17.3, §7).

When a document of a batch finishes the pipeline (`processed` or `needs_review`), the pipeline
calls `merge_neighbours`. It compares the document with its neighbours in the batch: the documents
just before and after it in upload order (`documents.seq`), not counting documents already merged
away. A neighbour still in the pipeline is compared when it finishes itself, so whichever of two
neighbours finishes second makes the decision. A lock per batch keeps two workers from deciding
about the same batch at once.

Two neighbours can be merged when both are images (not PDFs), finished, with one receipt each, not
statements, and each has an invoice. Then, `first` being the earlier one:

- **strong signal:** the same merchant and the same invoice or order number. Merged at once,
  unless the user has already reviewed or corrected either invoice: then it is only suggested, so
  their edits are never thrown away.
- **weak signal:** `first` has no total, `second` has no header (no merchant and no invoice or
  order number), and their merchants don't differ. Shown as a "Merge?" suggestion in the batch.

Merging copies `second`'s page images after `first`'s (under `first`'s own files, so `first` never
points into another document's files) and moves `first` back to `triage` to be extracted again
with every page. `second` becomes `merged`, pointing at `first`, and its invoice is deleted;
its own pages and files are kept, so a split can bring it back. The pair's row in
`merge_suggestions` records what became of it.

`split` undoes every merge into a document: the copied pages and their files are removed, each
merged document is its own again, and all of them are extracted again. Every pair among them is
marked `split`, and a dismissed or split pair is never suggested or merged again.

Two parts cut from one upload (S-34.11) are separate bills by triage's reading: they are never
merged or suggested as a merge with each other.

Running `merge_neighbours` again changes nothing: a merged document is skipped, and an existing
suggestion is kept as it is.
"""

import io
import logging
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, exists, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents.filetypes import PDF, TEXT
from app.documents.keys import document_prefix, page_key
from app.documents.kinds import STATEMENT_KINDS
from app.documents.refs import normalise_ref
from app.documents.states import transition
from app.models import (
    Correction,
    Document,
    DocumentPage,
    DocumentStatus,
    Invoice,
    Merchant,
    MergeSignal,
    MergeState,
    MergeSuggestion,
)
from app.models.invoice import REVIEW_UNREVIEWED
from app.pipeline.save import normalise_merchant_name
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

S = DocumentStatus

# Statuses of a document that finished the pipeline and can be merged or split.
FINISHED = frozenset({S.PROCESSED, S.NEEDS_REVIEW})
# Pairs that are never suggested or merged again.
SETTLED = frozenset({MergeState.DISMISSED, MergeState.SPLIT})

# Added to page numbers while closing a gap left by a split.
RENUMBER_OFFSET = 100_000


class MergeError(Exception):
    """A merge or split the user asked for can't be done now."""


class Changed(MergeError):
    """A document of the pair changed meanwhile (moved on, merged or deleted)."""


class NotMerged(MergeError):
    """Nothing was merged into this document."""


@dataclass(frozen=True)
class Candidate:
    """What the signals look at, for one finished document."""

    document: Document
    invoice: Invoice
    merchant: str | None  # normalised
    refs: frozenset[tuple[str, str]]  # ("invoice", "inv1042"), ("order", …), normalised
    has_total: bool
    untouched: bool  # not reviewed or corrected by the user

    @property
    def has_header(self) -> bool:
        return self.merchant is not None or bool(self.refs)


def _batch_lock(db: Session, batch_id: uuid.UUID) -> None:
    """One merge decision per batch at a time. Released at commit or rollback."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"merge:{batch_id}"},
    )


def _invoice(db: Session, document_id: uuid.UUID) -> Invoice | None:
    return db.scalar(select(Invoice).where(Invoice.document_id == document_id))


def candidate(db: Session, document: Document) -> Candidate | None:
    """`document` as a merge candidate, or None if it can't be merged (see the module doc)."""
    triage: dict[str, Any] = document.triage or {}
    if (
        document.status not in FINISHED
        or document.merged_into is not None
        or document.batch_id is None
        or document.mime in (PDF.mime, TEXT.mime)
        or document.doc_kind in STATEMENT_KINDS
        or int(triage.get("receipts_in_image") or 0) > 1
    ):
        return None
    invoice = _invoice(db, document.id)
    if invoice is None:
        return None
    name: str | None = None
    if invoice.merchant_id is not None:
        name = db.scalar(select(Merchant.normalised_name).where(Merchant.id == invoice.merchant_id))
    if not name and triage.get("merchant_name"):
        name = normalise_merchant_name(str(triage["merchant_name"]))
    refs = {
        (kind, ref)
        for kind, value in (("invoice", invoice.invoice_no), ("order", invoice.order_no))
        if (ref := normalise_ref(value)) is not None
    }
    corrected = db.scalar(select(exists().where(Correction.invoice_id == invoice.id)))
    return Candidate(
        document=document,
        invoice=invoice,
        merchant=name or None,
        refs=frozenset(refs),
        has_total=invoice.grand_total is not None
        and "total" not in (triage.get("missing_parts") or []),
        untouched=invoice.review_status == REVIEW_UNREVIEWED and not corrected,
    )


def signal(first: Candidate, second: Candidate) -> MergeSignal | None:
    """Whether `second`, uploaded just after `first`, may be more pages of the same invoice."""
    if first.merchant is None:
        return None
    split_from = first.document.split_from
    if split_from is not None and split_from == second.document.split_from:
        return None  # parts of one upload: separate bills (S-34.11)
    if first.merchant == second.merchant and first.refs & second.refs:
        return MergeSignal.STRONG
    if second.merchant in (None, first.merchant) and not first.has_total and not second.has_header:
        return MergeSignal.WEAK
    return None


def neighbours(db: Session, document: Document) -> tuple[Document | None, Document | None]:
    """The documents just before and after `document` in its batch, not counting documents
    already merged away."""
    shown = select(Document).where(
        Document.user_id == document.user_id,
        Document.batch_id == document.batch_id,
        Document.merged_into.is_(None),
        Document.id != document.id,
    )
    before = db.scalar(
        shown.where(Document.seq < document.seq).order_by(Document.seq.desc()).limit(1)
    )
    after = db.scalar(shown.where(Document.seq > document.seq).order_by(Document.seq).limit(1))
    return before, after


def _pair(db: Session, first: Document, second: Document) -> MergeSuggestion | None:
    return db.scalar(
        select(MergeSuggestion).where(
            MergeSuggestion.first_id == first.id, MergeSuggestion.second_id == second.id
        )
    )


def _record(
    db: Session,
    first: Document,
    second: Document,
    signal: MergeSignal,
    state: MergeState,
    *,
    keep_existing: bool = False,
) -> None:
    """Set the pair's state, adding its row if there is none. With `keep_existing`, an existing
    row is left as it is."""
    statement = insert(MergeSuggestion).values(
        user_id=first.user_id,
        batch_id=first.batch_id,
        first_id=first.id,
        second_id=second.id,
        signal=signal.value,
        state=state.value,
    )
    unique = "uq_merge_suggestions_first_id_second_id"
    db.execute(
        statement.on_conflict_do_nothing(constraint=unique)
        if keep_existing
        else statement.on_conflict_do_update(
            constraint=unique, set_={"state": state.value, "updated_at": func.now()}
        )
    )


def _pages(db: Session, document_id: uuid.UUID) -> list[DocumentPage]:
    return list(
        db.scalars(
            select(DocumentPage)
            .where(DocumentPage.document_id == document_id)
            .order_by(DocumentPage.page_no)
        )
    )


def _merge(
    db: Session,
    storage: Storage,
    first: Document,
    second: Document,
    signal: MergeSignal,
    written: list[str],
) -> None:
    """Add `second`'s pages after `first`'s and park `second` as merged (see the module doc).
    Keys of files written are added to `written`, to delete if the caller's commit fails."""
    next_no = len(_pages(db, first.id)) + 1
    added = _pages(db, second.id)
    for offset, page in enumerate(added):
        page_no = next_no + offset
        ext = page.file_key.rsplit(".", 1)[-1]
        key = page_key(first.user_id, first.id, page_no, ext)
        with storage.open(page.file_key) as handle:
            storage.save(key, io.BytesIO(handle.read()))
        written.append(key)
        db.add(
            DocumentPage(
                user_id=first.user_id,
                document_id=first.id,
                page_no=page_no,
                file_key=key,
                source_key=page.source_key,
                mime=page.mime,
                width=page.width,
                height=page.height,
                source_kind=page.source_kind,
                text=page.text,
                markdown=page.markdown,
                pdf_kind=page.pdf_kind,
                quality=page.quality,
            )
        )
    first.page_count = next_no - 1 + len(added)
    db.execute(delete(Invoice).where(Invoice.document_id == second.id))
    details = {"action": "merge", "signal": signal.value}
    transition(db, second, S.MERGED, {**details, "into": str(first.id)})
    second.merged_into = first.id
    transition(db, first, S.TRIAGE, {**details, "merged": str(second.id), "stage": "extract"})
    _record(db, first, second, signal, MergeState.MERGED)
    db.flush()
    log.info("merge: document %s added to %s (%s)", second.id, first.id, signal.value)


def _commit_or_clean(db: Session, storage: Storage, written: Sequence[str]) -> None:
    try:
        db.commit()
    except BaseException:
        db.rollback()
        _delete_files(storage, written)
        raise


def _delete_files(storage: Storage, keys: Iterable[str]) -> None:
    for key in keys:
        try:
            storage.delete_prefix(key)
        except Exception:  # only wasted space
            log.exception("merge: could not delete a page file")


def _queue_extract(user_id: uuid.UUID, document_ids: Iterable[uuid.UUID]) -> None:
    from app.pipeline.tasks import queue_stage  # the pipeline calls this module

    for document_id in document_ids:
        try:
            queue_stage("extract", str(user_id), str(document_id))
        except Exception:  # saved as triage; it can be queued again later
            log.exception("merge: could not queue document %s", document_id)


def merge_neighbours(
    user_id: uuid.UUID, document_id: uuid.UUID, storage: Storage | None = None
) -> uuid.UUID | None:
    """Called when a document finishes the pipeline: merge it with a neighbour, or suggest it.
    Returns the ID of the document merged into (queued for extraction), if any."""
    storage = storage or get_storage()
    written: list[str] = []
    with user_session(user_id) as db:
        document = db.scalar(select(Document).where(Document.id == document_id))
        if document is None or document.batch_id is None:
            return None
        _batch_lock(db, document.batch_id)
        db.refresh(document)  # as it is now that we hold the lock
        this = candidate(db, document)
        if this is None:
            return None
        before, after = neighbours(db, document)
        merged_into: uuid.UUID | None = None
        for first_doc, second_doc in ((before, document), (document, after)):
            if first_doc is None or second_doc is None:
                continue
            other = candidate(db, first_doc if second_doc is document else second_doc)
            if other is None:
                continue
            first, second = (other, this) if second_doc is document else (this, other)
            found = signal(first, second)
            if found is None:
                continue
            pair = _pair(db, first.document, second.document)
            if pair is not None and pair.state in SETTLED:
                continue
            if found == MergeSignal.STRONG and first.untouched and second.untouched:
                _merge(db, storage, first.document, second.document, found, written)
                merged_into = first.document.id
                break
            _record(
                db,
                first.document,
                second.document,
                found,
                MergeState.SUGGESTED,
                keep_existing=True,
            )
            log.info("merge: suggested %s + %s (%s)", first_doc.id, second_doc.id, found.value)
        _commit_or_clean(db, storage, written)
    if merged_into is not None:
        _queue_extract(user_id, [merged_into])
    return merged_into


def open_suggestions(db: Session, user_id: uuid.UUID, batch_id: uuid.UUID) -> list[MergeSuggestion]:
    """The batch's "Merge?" suggestions whose documents are both still their own."""
    first = select(Document.id).where(
        Document.id == MergeSuggestion.first_id, Document.merged_into.is_(None)
    )
    second = select(Document.id).where(
        Document.id == MergeSuggestion.second_id, Document.merged_into.is_(None)
    )
    return list(
        db.scalars(
            select(MergeSuggestion)
            .where(
                MergeSuggestion.user_id == user_id,
                MergeSuggestion.batch_id == batch_id,
                MergeSuggestion.state == MergeState.SUGGESTED,
                first.exists(),
                second.exists(),
            )
            .order_by(MergeSuggestion.created_at, MergeSuggestion.id)
        )
    )


def get_suggestion(
    db: Session, user_id: uuid.UUID, batch_id: uuid.UUID, suggestion_id: uuid.UUID
) -> MergeSuggestion | None:
    return db.scalar(
        select(MergeSuggestion).where(
            MergeSuggestion.id == suggestion_id,
            MergeSuggestion.user_id == user_id,
            MergeSuggestion.batch_id == batch_id,
        )
    )


def accept(db: Session, suggestion: MergeSuggestion, storage: Storage | None = None) -> uuid.UUID:
    """The user merges a suggested pair. Returns the document merged into, queued for
    extraction. `Changed` if either document moved on meanwhile or the pair is no longer open."""
    storage = storage or get_storage()
    _batch_lock(db, suggestion.batch_id)
    db.refresh(suggestion)
    first = db.get(Document, suggestion.first_id, populate_existing=True)
    second = db.get(Document, suggestion.second_id, populate_existing=True)
    if (
        suggestion.state != MergeState.SUGGESTED
        or first is None
        or second is None
        or any(d.status not in FINISHED or d.merged_into is not None for d in (first, second))
    ):
        db.rollback()
        raise Changed("These documents changed meanwhile. Reload and try again.")
    written: list[str] = []
    _merge(db, storage, first, second, MergeSignal(suggestion.signal), written)
    _commit_or_clean(db, storage, written)
    _queue_extract(first.user_id, [first.id])
    return first.id


def dismiss(db: Session, suggestion: MergeSuggestion) -> None:
    """The user says a suggested pair are separate invoices: never suggest it again."""
    if suggestion.state == MergeState.SUGGESTED:
        suggestion.state = MergeState.DISMISSED
    db.commit()


def merged_parts(db: Session, document: Document) -> list[Document]:
    """The documents merged into `document`, in upload order."""
    return list(
        db.scalars(
            select(Document)
            .where(Document.user_id == document.user_id, Document.merged_into == document.id)
            .order_by(Document.seq)
        )
    )


def split(db: Session, document: Document, storage: Storage | None = None) -> list[uuid.UUID]:
    """Undo every merge into `document` (see the module doc). Returns the IDs of the documents
    queued for extraction: `document` first, then the parts. `NotMerged` if nothing was merged
    into it, `Changed` if it is still in the pipeline."""
    storage = storage or get_storage()
    if document.batch_id is not None:
        _batch_lock(db, document.batch_id)
    db.refresh(document)
    parts = merged_parts(db, document)
    if not parts:
        db.rollback()
        raise NotMerged("Nothing was merged into this document.")
    if document.status not in FINISHED:
        db.rollback()
        raise Changed("This document is still being processed. Try again when it's done.")

    prefixes = tuple(f"{document_prefix(p.user_id, p.id)}/" for p in parts)
    own = document_prefix(document.user_id, document.id) + "/"
    removed: list[str] = []
    kept: list[DocumentPage] = []
    for page in _pages(db, document.id):
        if page.source_key.startswith(prefixes):
            if page.file_key.startswith(own):  # never another document's file
                removed.append(page.file_key)
            db.delete(page)
        else:
            kept.append(page)
    db.flush()
    if [p.page_no for p in kept] != list(range(1, len(kept) + 1)):
        # Close the gap, keeping the order: out of the way first, as page numbers are unique.
        for page in kept:
            page.page_no += RENUMBER_OFFSET
        db.flush()
        for page_no, page in enumerate(kept, start=1):
            page.page_no = page_no
    document.page_count = len(kept)

    group = [document, *parts]
    # Every pair of the group, so no two of them are merged again (pairs never suggested get a
    # row too; their signal says nothing then).
    for first_index, first in enumerate(group):
        for second in group[first_index + 1 :]:
            _record(db, first, second, MergeSignal.STRONG, MergeState.SPLIT)
    transition(db, document, S.TRIAGE, {"action": "split", "stage": "extract"})
    for part in parts:
        transition(db, part, S.TRIAGE, {"action": "split", "from": str(document.id)})
        part.merged_into = None
    db.commit()
    log.info("merge: document %s split into %d documents", document.id, len(group))
    _delete_files(storage, removed)
    queued = [d.id for d in group]
    _queue_extract(document.user_id, queued)
    return queued

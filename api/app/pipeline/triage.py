"""Triage: what a document is, from one small-model call (S-6.2, architecture §4.1 stages 4 and 5).

The call gets every page image in page order, plus the text layer of digital PDF pages (capped,
and wrapped as document data so text in a PDF can't pose as instructions). A PDF longer than
`PDF_MAX_PAGES` (only a statement may be, S-34.7) sends its first `LONG_PDF_PAGES` pages only, and
the user message says so (`first_pages.md`). The prompt, the user
message and the schema are the versioned files in `schemas/triage/v9/` (v2 adds the `contract`
kind, S-21.4; v3 makes boarding passes and check-in reminders `not_a_bill`, S-22.1; v4 gives each
bill's pages and the receipts on each page, S-34.11; v5 a box around each receipt when a page holds
several, S-34.12; v6 the `travel_record` kind for a boarding pass, itinerary or other document
naming a flight with no price, S-34.20; v7 tells the model what the user said the file is, S-34.21;
v8 names card bill payments and transfers, S-34.26; v9 reads a train or bus ticket with no fare as a
`travel_record` and a cab receipt as travel, S-34.35; v1 to v8 stay for the evaluation comparison).

What the user said the file is (`user_kind`, S-34.21, `app.documents.kinds`) comes first:

- a bank or card statement, or a contract: no call is made. The document is read as one, and the
  stored triage says so (`skipped`);
- anything else: the user message says it, and the model follows it unless the file clearly isn't
  that. When its `doc_kind` doesn't fit the user's kind, the document goes to `needs_review` with
  a reason saying both, and `kind_mismatch` in the stored triage, for the user to decide. It isn't
  split or routed until then.

The answer is stored whole in `documents.triage`; `doc_kind` is copied to its column. Then the
document is routed:

- not a bill → `not_a_bill`, with the model's short reason as `rejection_reason`;
- a card bill payment, or a transfer to the user's own name → `not_a_bill` too: money moved, not
  spent (S-34.26, `app.documents.money_moved`);
- several bills on separate pages (not a statement or contract, not a part already, not longer
  than `PDF_MAX_PAGES`) → `split`: each bill's pages become a document of their own, triaged and
  read on its own (S-34.11, `app.documents.splitting`);
- a travel record → stays in `triage`; the extract stage reads its flights instead of an invoice,
  and it never counts as spend (S-34.20, `app.pipeline.travel_record`);
- a bank or card statement → stays in `triage`; the extract stage matches its account and type
  instead of reading an invoice (S-25.1, `app.pipeline.statement`);
- anything else longer than `PDF_MAX_PAGES` → `failed`, "PDF has too many pages", before any
  extraction call (S-34.7);
- a screenshot that doesn't show the total → `unclear_image`, asking for one that does (S-18.1).
  Screenshots skip the quality gate's blur and lighting checks, so this is their legibility check;
- several receipts in one photo or on one page → each cropped into a part of its own, and the
  document `split` (S-34.12, `app.documents.receipts`); when their boxes can't be told, or a crop
  isn't clear enough, `needs_review` with "Mark the receipts", for the user to draw them;
- a service contract → stays in `triage`; the extract stage reads its terms instead of an invoice
  (S-21.4, `app.pipeline.contract`);
- anything else → stays in `triage`, and the pipeline goes on to extraction.

Running the stage again makes a new call and overwrites the same fields, never adds rows (the
`llm_calls` log keeps one row per call). An AI error propagates, so the stage gives up and the
document becomes `failed` with the error's class name.
"""

import json
import logging
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import Stage, get_settings
from app.documents.filetypes import PDF
from app.documents.kinds import (
    CONTRACT,
    KIND_MISMATCH,
    NOT_A_BILL,
    OFFERED,
    SKIPPED,
    SKIPS_TRIAGE,
    STATEMENT_KINDS,
    TRAVEL_RECORD,
    UserKind,
    fits,
    mismatch_reason,
)
from app.documents.money_moved import as_not_a_bill, left_out_reason
from app.documents.receipts import (
    MARK_RECEIPTS,
    SEVERAL_ACROSS_PAGES,
    crop_receipts,
    croppable,
)
from app.documents.splitting import PageRange, part_ranges, split_document
from app.documents.states import transition
from app.llm.base import ChatMessage, ImageInput, JsonSchema, LLMConfigError
from app.llm.router import CallContext, get_provider
from app.models import Document, DocumentPage, DocumentStatus
from app.pipeline.pages import document_text as pages_text
from app.pipeline.pages import load_pages, page_images
from app.pipeline.preprocess import REASONS, SCREENSHOT, TOO_MANY_PAGES
from app.pipeline.quality import notify_unclear
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

PROMPT_DIR = Path("triage") / "v9"
PROMPT_VERSION = "triage/v9"
SCHEMA_NAME = "triage"


# A PDF longer than PDF_MAX_PAGES is sorted by its first pages only (S-34.7).
LONG_PDF_PAGES = 5

# Text-layer caps, so a long PDF can't blow up the cost of a classification call.
PAGE_TEXT_LIMIT = 4_000
TOTAL_TEXT_LIMIT = 16_000

# What the user sees (rejection_reason) after each stopping route.
NOT_A_BILL_DEFAULT = "This doesn't look like a bill"
SCREENSHOT_NO_TOTAL = "Total not visible — take a screenshot that shows the total"
SCREENSHOT_UNCLEAR_TITLE = "Screenshot has no total — take it again"


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str
    first_pages: str
    document_text: str
    schema: JsonSchema
    # "The person who uploaded it says it is {user_kind}." and the words for each kind (S-34.21).
    user_kind: str
    user_kinds: dict[str, str]


@cache
def load_prompt(schemas_path: Path) -> Prompt:
    """The triage prompt files in `<schemas_path>/triage/v9/`."""
    folder = schemas_path / PROMPT_DIR
    try:
        return Prompt(
            system=(folder / "prompt.md").read_text(encoding="utf-8").strip(),
            user=(folder / "user.md").read_text(encoding="utf-8").strip(),
            first_pages=(folder / "first_pages.md").read_text(encoding="utf-8").strip(),
            document_text=(folder / "document_text.md").read_text(encoding="utf-8").strip(),
            schema=json.loads((folder / "schema.json").read_text(encoding="utf-8")),
            user_kind=(folder / "user_kind.md").read_text(encoding="utf-8").strip(),
            user_kinds=json.loads((folder / "user_kinds.json").read_text(encoding="utf-8")),
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise LLMConfigError(
            f"could not read the triage prompt in {folder} ({type(exc).__name__}); "
            "check SCHEMAS_PATH"
        ) from None


def document_text(pages: list[DocumentPage], template: str) -> str | None:
    """The text layer of the digital PDF pages, capped for triage; None if none."""
    return pages_text(pages, template, page_limit=PAGE_TEXT_LIMIT, total_limit=TOTAL_TEXT_LIMIT)


def build_request(
    prompt: Prompt,
    pages: list[DocumentPage],
    storage: Storage,
    *,
    max_pages: int | None = None,
    user_kind: UserKind | None = None,
) -> tuple[list[ChatMessage], list[ImageInput]]:
    """The user message and page images for one document. With more than `max_pages` pages, only
    the first `LONG_PDF_PAGES` are sent (S-34.7). `user_kind` is what the user said it is
    (S-34.21)."""
    shown = pages[:LONG_PDF_PAGES] if max_pages is not None and len(pages) > max_pages else pages
    images = page_images(shown, storage)
    content = prompt.user.replace("{page_count}", str(len(pages)))
    if user_kind is not None:
        said = prompt.user_kinds[user_kind.value]
        content = f"{content}\n\n{prompt.user_kind.replace('{user_kind}', said)}"
    if len(shown) < len(pages):
        note = prompt.first_pages.replace("{shown}", str(len(shown)))
        content = f"{content}\n\n{note.replace('{page_count}', str(len(pages)))}"
    text = document_text(shown, prompt.document_text)
    if text is not None:
        content = f"{content}\n\n{text}"
    return [{"role": "user", "content": content}], images


def is_screenshot(result: dict[str, Any], pages: list[DocumentPage]) -> bool:
    """Triage saw a screenshot, or preprocessing marked a page as one (so the quality gate
    skipped its blur and lighting checks)."""
    return result.get("source_kind") == SCREENSHOT or any(
        page.source_kind == SCREENSHOT for page in pages
    )


def split_ranges(
    result: dict[str, Any], document: Document, pages: list[DocumentPage]
) -> list[PageRange]:
    """The parts to cut the document into (S-34.11), or [] when it isn't split: it is not a bill,
    a statement or a contract, it is a part already, it is too long to have been seen whole, or
    its bills don't start on different pages. Outside a PDF, a bill can start a part only on a
    page that starts a new photo: the tiles of one tall screenshot overlap, and are never cut."""
    kinds = (NOT_A_BILL, CONTRACT, TRAVEL_RECORD, *STATEMENT_KINDS)
    if not result["is_bill"] or result["doc_kind"] in kinds:
        return []
    if document.split_from is not None or len(pages) > get_settings().pdf_max_pages:
        return []
    bills = [b for b in result.get("bills") or [] if isinstance(b, dict)]
    if document.mime != PDF.mime:
        bills = [b for b in bills if _starts_a_photo(pages, b.get("first_page"))]
    ranges = part_ranges(bills, len(pages))
    return ranges if len(ranges) > 1 else []


def _starts_a_photo(pages: list[DocumentPage], first_page: Any) -> bool:
    """Page `first_page` (from 1) is the first page made from its uploaded file."""
    if not isinstance(first_page, int) or not 1 <= first_page <= len(pages):
        return False
    return first_page == 1 or pages[first_page - 1].source_key != pages[first_page - 2].source_key


def route(
    result: dict[str, Any], *, screenshot: bool = False
) -> tuple[DocumentStatus | None, str | None]:
    """Where a triage result sends the document: a status that ends the pipeline and the reason
    shown with it, or (None, None) to go on to extraction. Several receipts are cropped by the
    caller when they can be (`app.documents.receipts`)."""
    if result["doc_kind"] == TRAVEL_RECORD:
        return None, None  # its flights are read by the extract stage (S-34.20)
    if not result["is_bill"] or result["doc_kind"] == NOT_A_BILL:
        return DocumentStatus.NOT_A_BILL, result.get("not_a_bill_reason") or NOT_A_BILL_DEFAULT
    if result["doc_kind"] in STATEMENT_KINDS:
        return None, None  # its account and type are found by the extract stage (S-25.1)
    if result["doc_kind"] == CONTRACT:
        return None, None  # its terms are read by the extract stage (S-21.4)
    if screenshot and "total" in result.get("missing_parts", []):
        return DocumentStatus.UNCLEAR_IMAGE, SCREENSHOT_NO_TOTAL
    if result["receipts_in_image"] > 1:
        return DocumentStatus.NEEDS_REVIEW, MARK_RECEIPTS
    return None, None


def answered_kind(result: dict[str, Any]) -> str:
    """The doc_kind a triage answer routes by: `not_a_bill` for any non-bill but a travel
    record."""
    kind = str(result["doc_kind"])
    return kind if result["is_bill"] or kind == TRAVEL_RECORD else NOT_A_BILL


def stored_user_kind(document: Document) -> UserKind | None:
    """What the user said the document is, or None for "Detect automatically". A kind that isn't
    offered yet (investment, until S-34.22) has no reading of its own, so it is detected."""
    if not document.user_kind:
        return None
    kind = UserKind(document.user_kind)
    return kind if kind in OFFERED else None


def triage_document(db: Session, document: Document, storage: Storage | None = None) -> None:
    """The triage stage's work for one document: classify it, store the result, and route it."""
    storage = storage or get_storage()
    pages = load_pages(db, document)
    max_pages = get_settings().pdf_max_pages
    user_kind = stored_user_kind(document)
    if user_kind in SKIPS_TRIAGE:
        _as_the_user_says(db, document, storage, user_kind, pages, max_pages)
        return

    prompt = load_prompt(get_settings().schemas_path)
    messages, images = build_request(
        prompt, pages, storage, max_pages=max_pages, user_kind=user_kind
    )
    result, _ = get_provider(Stage.TRIAGE).complete_structured(
        prompt.system,
        messages,
        images,
        prompt.schema,
        SCHEMA_NAME,
        context=CallContext(
            user_id=document.user_id, document_id=document.id, prompt_version=PROMPT_VERSION
        ),
    )

    # Built whole, then assigned once: a JSONB dict changed in place after a query has flushed it
    # is never saved (the "not what you said" mark was lost that way, S-36.6).
    stored: dict[str, Any] = {**result, "prompt_version": PROMPT_VERSION}
    moved = left_out_reason(db, document.user_id, result)
    if moved is not None:
        result = as_not_a_bill(result, moved)  # the model's own answer stays stored
    kind = answered_kind(result)
    # Not what the user said: they decide, before it is split or read (S-34.21).
    why: str | None = None
    if user_kind is not None:
        stored["user_kind"] = user_kind.value
        if not fits(user_kind, kind):
            stored[KIND_MISMATCH] = True
            why = mismatch_reason(user_kind, kind, result.get("not_a_bill_reason"))
    document.triage = stored
    if why is not None:
        _settle(db, document, storage, None, DocumentStatus.NEEDS_REVIEW, why)
        return

    ranges = split_ranges(result, document, pages)
    if ranges:
        document.doc_kind = result["doc_kind"]
        document.account_id = None
        split_document(db, document, ranges, pages, storage)
        return

    status, reason = route(result, screenshot=is_screenshot(result, pages))
    too_long = len(pages) > max_pages and result["doc_kind"] not in STATEMENT_KINDS
    if too_long and status != DocumentStatus.NOT_A_BILL:
        # Only a statement may be this long (S-34.7): an invoice would be read in one call.
        status, reason = DocumentStatus.FAILED, REASONS[TOO_MANY_PAGES]
    not_a_bill = status == DocumentStatus.NOT_A_BILL
    doc_kind = NOT_A_BILL if not_a_bill else result["doc_kind"]
    _settle(db, document, storage, doc_kind, status, reason)


def _as_the_user_says(
    db: Session,
    document: Document,
    storage: Storage,
    user_kind: UserKind,
    pages: list[DocumentPage],
    max_pages: int,
) -> None:
    """Read a document the user said is a statement or a contract as one, with no triage call
    (S-34.21). A contract longer than `max_pages` fails as any other non-statement does."""
    doc_kind = SKIPS_TRIAGE[user_kind]
    document.triage = {"user_kind": user_kind.value, "doc_kind": doc_kind, SKIPPED: True}
    status: DocumentStatus | None = None
    reason: str | None = None
    if doc_kind not in STATEMENT_KINDS and len(pages) > max_pages:
        status, reason = DocumentStatus.FAILED, REASONS[TOO_MANY_PAGES]
    _settle(db, document, storage, doc_kind, status, reason)


def _settle(
    db: Session,
    document: Document,
    storage: Storage,
    doc_kind: str | None,
    status: DocumentStatus | None,
    reason: str | None,
) -> None:
    """Save where triage sends the document: its kind, and a status that ends the pipeline with
    the reason shown (None: on to extraction). Several receipts are cropped when they can be."""
    document.doc_kind = doc_kind
    document.rejection_reason = reason
    document.receipt_boxes = None
    if doc_kind not in STATEMENT_KINDS:
        document.account_id = None  # read as a statement before, but not any more
    db.flush()
    if status is None:
        return
    if reason == MARK_RECEIPTS:
        if croppable(document):
            if crop_receipts(db, document, document.triage or {}, storage):
                return  # cropped: each receipt is a part of its own (S-34.12)
        elif document.split_box is None:
            document.rejection_reason = SEVERAL_ACROSS_PAGES

    log.info("triage: document %s → %s (%s)", document.id, status.value, document.doc_kind)
    details: dict[str, str | None] = {"stage": "triage", "doc_kind": document.doc_kind}
    if status == DocumentStatus.UNCLEAR_IMAGE:
        details["reason"] = "total_not_visible"
    if status == DocumentStatus.FAILED:
        details["reason"] = TOO_MANY_PAGES
    if (document.triage or {}).get(KIND_MISMATCH):
        details["reason"] = KIND_MISMATCH
    transition(db, document, status, details)
    if status == DocumentStatus.UNCLEAR_IMAGE:
        notify_unclear(db, document, [], combined=False, title=SCREENSHOT_UNCLEAR_TITLE)

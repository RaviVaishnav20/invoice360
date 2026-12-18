"""Triage: what a document is, from one small-model call (S-6.2, architecture §4.1 stages 4 and 5).

The call gets every page image in page order, plus the text layer of digital PDF pages (capped,
and wrapped as document data so text in a PDF can't pose as instructions). The prompt, the user
message and the schema are the versioned files in `schemas/triage/v1/`.

The answer is stored whole in `documents.triage`; `doc_kind` is copied to its column. Then the
document is routed:

- not a bill → `not_a_bill`, with the model's short reason as `rejection_reason`;
- a bank or card statement → parked as `processed` with a note, until statements arrive in M6;
- several receipts in one image → `needs_review`, asking for one photo per receipt;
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
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Stage, get_settings
from app.documents.states import transition
from app.llm.base import ChatMessage, ImageInput, ImageMediaType, JsonSchema, LLMConfigError
from app.llm.router import CallContext, get_provider
from app.models import Document, DocumentPage, DocumentStatus
from app.pipeline.preprocess import DIGITAL
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

PROMPT_DIR = Path("triage") / "v1"
PROMPT_VERSION = "triage/v1"
SCHEMA_NAME = "triage"

NOT_A_BILL = "not_a_bill"
STATEMENT_KINDS = frozenset({"bank_statement", "card_statement"})

# Text-layer caps, so a long PDF can't blow up the cost of a classification call.
PAGE_TEXT_LIMIT = 4_000
TOTAL_TEXT_LIMIT = 16_000

# What the user sees (rejection_reason) after each stopping route.
NOT_A_BILL_DEFAULT = "This doesn't look like a bill"
STATEMENT_PARKED = "Statements supported in M6"
SEVERAL_RECEIPTS = "Several receipts in one photo — please photograph separately"

_IMAGE_TYPES: frozenset[str] = frozenset({"image/jpeg", "image/png", "image/gif", "image/webp"})
_TEXT_END = "</document_text>"


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str
    document_text: str
    schema: JsonSchema


@cache
def load_prompt(schemas_path: Path) -> Prompt:
    """The triage prompt files in `<schemas_path>/triage/v1/`."""
    folder = schemas_path / PROMPT_DIR
    try:
        return Prompt(
            system=(folder / "prompt.md").read_text(encoding="utf-8").strip(),
            user=(folder / "user.md").read_text(encoding="utf-8").strip(),
            document_text=(folder / "document_text.md").read_text(encoding="utf-8").strip(),
            schema=json.loads((folder / "schema.json").read_text(encoding="utf-8")),
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise LLMConfigError(
            f"could not read the triage prompt in {folder} ({type(exc).__name__}); "
            "check SCHEMAS_PATH"
        ) from None


def document_text(pages: list[DocumentPage], template: str) -> str | None:
    """The text layer of the digital PDF pages, capped, in the prompt's wrapper; None if none."""
    parts: list[str] = []
    budget = TOTAL_TEXT_LIMIT
    for page in pages:
        if page.pdf_kind != DIGITAL or not page.text or budget <= 0:
            continue
        # The closing tag can't appear inside, so the text can't end the data block early.
        text = page.text.replace(_TEXT_END, "")[: min(PAGE_TEXT_LIMIT, budget)].strip()
        budget -= len(text)
        parts.append(f'<page number="{page.page_no}">\n{text}\n</page>')
    if not parts:
        return None
    return template.replace("{pages}", "\n".join(parts))


def build_request(
    prompt: Prompt, pages: list[DocumentPage], storage: Storage
) -> tuple[list[ChatMessage], list[ImageInput]]:
    """The user message and page images for one document."""
    images: list[ImageInput] = []
    for page in pages:
        if page.mime not in _IMAGE_TYPES:
            raise LLMConfigError(f"page {page.page_no} is {page.mime}, not an image a model reads")
        with storage.open(page.file_key) as handle:
            images.append(ImageInput(handle.read(), cast(ImageMediaType, page.mime)))
    content = prompt.user.replace("{page_count}", str(len(pages)))
    text = document_text(pages, prompt.document_text)
    if text is not None:
        content = f"{content}\n\n{text}"
    return [{"role": "user", "content": content}], images


def route(result: dict[str, Any]) -> tuple[DocumentStatus | None, str | None]:
    """Where a triage result sends the document: a status that ends the pipeline and the reason
    shown with it, or (None, None) to go on to extraction."""
    if not result["is_bill"] or result["doc_kind"] == NOT_A_BILL:
        return DocumentStatus.NOT_A_BILL, result.get("not_a_bill_reason") or NOT_A_BILL_DEFAULT
    if result["doc_kind"] in STATEMENT_KINDS:
        return DocumentStatus.PROCESSED, STATEMENT_PARKED
    if result["receipts_in_image"] > 1:
        return DocumentStatus.NEEDS_REVIEW, SEVERAL_RECEIPTS
    return None, None


def triage_document(db: Session, document: Document, storage: Storage | None = None) -> None:
    """The triage stage's work for one document: classify it, store the result, and route it."""
    storage = storage or get_storage()
    prompt = load_prompt(get_settings().schemas_path)
    pages = list(
        db.scalars(
            select(DocumentPage)
            .where(DocumentPage.document_id == document.id)
            .order_by(DocumentPage.page_no)
        )
    )
    if not pages:
        raise LLMConfigError("document has no pages to triage")
    messages, images = build_request(prompt, pages, storage)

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

    status, reason = route(result)
    not_a_bill = status == DocumentStatus.NOT_A_BILL
    document.triage = {**result, "prompt_version": PROMPT_VERSION}
    document.doc_kind = NOT_A_BILL if not_a_bill else result["doc_kind"]
    document.rejection_reason = reason
    db.flush()
    if status is None:
        return

    log.info("triage: document %s → %s (%s)", document.id, status.value, document.doc_kind)
    transition(db, document, status, {"stage": "triage", "doc_kind": document.doc_kind})

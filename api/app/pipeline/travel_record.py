"""Travel record: the flights on a document with no price, read instead of an invoice (S-34.20),
and from v2 (S-34.35) the legs of a train or bus ticket with no fare, each segment with its `mode`.

Triage v6 marks a boarding pass, flight itinerary, booking confirmation without the fare, check-in
reminder or airline email that names a flight as `travel_record`, and the extract stage hands it
here (`app.pipeline.tasks`). One call to the mid-tier model reads its flights with the versioned
files in `schemas/travel_record/v2/`: the system prompt (filled with the region rules of the
document's country, for its dates), the schema, and the user message, page labels, document text
and repair texts, as for contracts. An answer that doesn't load into `TravelRecord` gets one repair
call with the failing paths and rule names (never the values); a second failure propagates, so the
stage gives up and the document becomes `failed`.

The answer is stored in `documents.extraction`, and the user's flights are worked out again
(`app.flights.sync`), which adds this document's flights or links it to the ones it names already.
Then the document goes straight to `processed`. No invoice is made, so nothing is added to
spending; an invoice, contract or statement saved from an earlier reading of the same document is
deleted.

Values are document content: never log them.
"""

import datetime as dt
import json
import logging
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.config import Stage, get_settings
from app.documents.screenshots import user_lock
from app.documents.states import transition
from app.extraction.schema import load_region_rules
from app.flights.sync import TRAVEL_RECORD, sync_flights
from app.llm.base import ChatMessage, ImageInput, JsonSchema, LLMConfigError, SchemaValidationError
from app.llm.router import CallContext, StageRouter, get_provider
from app.models import Document, DocumentPage, DocumentStatus, Invoice
from app.pipeline.contract import drop_contract
from app.pipeline.extract import region_of, take_override
from app.pipeline.pages import document_text, load_pages, page_images, page_labels
from app.statements.save import drop_statement
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

PROMPT_DIR = Path("travel_record") / "v2"
PROMPT_VERSION = "travel_record/v2"
SCHEMA_NAME = "travel_record"

PAGE_TEXT_LIMIT = 12_000
TOTAL_TEXT_LIMIT = 40_000


class Segment(BaseModel):
    """One flight, train leg or bus leg as read (v2: `mode`). Dates load as `date`, so a
    malformed one fails and is repaired."""

    model_config = ConfigDict(extra="ignore")

    mode: Literal["flight", "train", "bus"] = "flight"
    origin: str | None = None
    destination: str | None = None
    departure_date: dt.date | None = None
    departure_time: str | None = Field(default=None, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    arrival_date: dt.date | None = None
    airline: str | None = None
    flight_number: str | None = None
    cabin: str | None = None
    pnr: str | None = None


class TravelRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    booking_reference: str | None = None
    supplier_references: list[str] | None = None
    passengers: list[str] | None = None
    segments: list[Segment] = Field(default_factory=list)


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str
    document_text: str
    repair: str
    no_region: str
    part_label: str
    page_label: str
    schema: JsonSchema


@cache
def load_prompt(schemas_path: Path) -> Prompt:
    """The travel record prompt files in `<schemas_path>/travel_record/v2/`."""
    folder = schemas_path / PROMPT_DIR

    def read(name: str) -> str:
        return (folder / name).read_text(encoding="utf-8").strip()

    try:
        return Prompt(
            system=read("prompt.md"),
            user=read("user.md"),
            document_text=read("document_text.md"),
            repair=read("repair.md"),
            no_region=read("no_region.md"),
            part_label=read("part_label.md"),
            page_label=read("page_label.md"),
            schema=json.loads(read("schema.json")),
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise LLMConfigError(
            f"could not read the travel record prompt in {folder} ({type(exc).__name__}); "
            "check SCHEMAS_PATH"
        ) from None


def system_prompt(schemas_path: Path, prompt: Prompt, triage: dict[str, Any]) -> str:
    rules = load_region_rules(schemas_path, region_of(triage))
    return prompt.system.replace("{region_rules}", rules or prompt.no_region)


def build_request(
    prompt: Prompt, pages: list[DocumentPage], storage: Storage
) -> tuple[list[ChatMessage], list[ImageInput]]:
    images = page_images(pages, storage, page_labels(pages, prompt.part_label, prompt.page_label))
    content = prompt.user.replace("{page_count}", str(len(pages)))
    text = document_text(
        pages, prompt.document_text, page_limit=PAGE_TEXT_LIMIT, total_limit=TOTAL_TEXT_LIMIT
    )
    if text is not None:
        content = f"{content}\n\n{text}"
    return [{"role": "user", "content": content}], images


def check_model(data: dict[str, Any]) -> TravelRecord:
    """The answer as `TravelRecord`, or `SchemaValidationError` with paths and error types only
    (Pydantic's own messages quote the input)."""
    try:
        return TravelRecord.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'/'.join(str(p) for p in e['loc']) or '<root>'} fails '{e['type']}'"
            for e in exc.errors()[:10]
        )
        raise SchemaValidationError(f"{SCHEMA_NAME}: {problems}") from None


def read_record(
    router: StageRouter,
    prompt: Prompt,
    system: str,
    messages: list[ChatMessage],
    images: list[ImageInput],
    context: CallContext,
) -> tuple[dict[str, Any], bool]:
    """The model's answer, checked, and whether it took the repair call."""

    def ask(request: list[ChatMessage]) -> dict[str, Any]:
        data, _ = router.complete_structured(
            system, request, images, prompt.schema, SCHEMA_NAME, context=context
        )
        check_model(data)
        return data

    try:
        return ask(messages), False
    except SchemaValidationError as exc:
        log.info("travel record: document %s failed the schema; repairing", context.document_id)
        errors = str(exc).removeprefix(f"{SCHEMA_NAME}: ")
        lines = "\n".join(f"- {problem}" for problem in errors.split("; "))
        repair: ChatMessage = {"role": "user", "content": prompt.repair.replace("{errors}", lines)}
        return ask([*messages, repair]), True


def extract_travel_record(db: Session, document: Document, storage: Storage | None = None) -> None:
    """The extract stage's work for a travel record: read its flights, work out the user's flights
    again, and finish the document as `processed` with no invoice."""
    storage = storage or get_storage()
    schemas_path = get_settings().schemas_path
    prompt = load_prompt(schemas_path)
    system = system_prompt(schemas_path, prompt, document.triage or {})
    messages, images = build_request(prompt, load_pages(db, document), storage)
    router = get_provider(Stage.EXTRACT, override=take_override(document, Stage.EXTRACT))
    context = CallContext(
        user_id=document.user_id, document_id=document.id, prompt_version=PROMPT_VERSION
    )

    data, repaired = read_record(router, prompt, system, messages, images, context)

    document.extraction = {"data": data, "prompt_version": PROMPT_VERSION, "repaired": repaired}
    db.execute(delete(Invoice).where(Invoice.document_id == document.id))
    drop_contract(db, document)
    drop_statement(db, document)
    details = {"stage": "extract", "doc_kind": TRAVEL_RECORD}
    transition(db, document, DocumentStatus.PROCESSED, details)
    user_lock(db, document.user_id)
    result = sync_flights(db, document.user_id)
    log.info(
        "travel record: document %s read with %d segment(s); user has %d flight(s) (repaired=%s)",
        document.id,
        len(data.get("segments") or []),
        result.flights,
        repaired,
    )

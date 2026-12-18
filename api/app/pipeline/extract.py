"""Extract: an invoice read into structured JSON by the mid-tier model (S-7.2, §4.1 stage 6, §5).

Until types have their own extractors (M2), every invoice uses the generic prompt in
`schemas/types/generic/v2/`. Its system prompt is filled with the triage category's description
and the region rules of the document's country. The schema is the base layer joined with the
category layer when the category has one (`compose_schema`).

The call gets every page image in page order, plus the text layer of digital PDF pages, wrapped
as document data. Each image is labelled (S-7.5): photos combined into one document, and tiles of a
tall image, are "Part i of n; parts may overlap", and the prompt says to copy overlapping lines
once; PDF pages are "Page i of n". The answer must match the schema (checked by the provider
layer) and load into `InvoiceExtraction` (real dates, amounts that fit NUMERIC(14,2)). If it
doesn't, one repair call is made with the failing paths and rule names (never the values). A
second failure propagates, so the stage gives up and the document becomes `failed`.

The invoice records the registry version that matches the prompt used (S-10.1): the
`generic.{country}.{category}` fallback version seeded from `types/generic/v2`, when it is in the
registry (`make seed-types`). Type resolution (S-10.2) replaces this.

The answer is stored whole in `documents.extraction`, with how it was asked for, and saved as the
document's invoice and line items (`app.pipeline.save`, S-7.3) in the same transaction. Running the
stage again makes a new call, overwrites the same column and replaces the invoice's values and line
items; only `llm_calls` gets new rows.
"""

import logging
import uuid
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, cast, get_args

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Provider, Stage, get_settings
from app.extraction.models import InvoiceExtraction
from app.extraction.schema import (
    BASE_VERSION,
    CATEGORIES,
    REGIONS,
    compose_schema,
    load_base,
    load_category,
    load_region_rules,
)
from app.llm.base import ChatMessage, ImageInput, JsonSchema, LLMConfigError, SchemaValidationError
from app.llm.router import CallContext, get_provider
from app.models import Document, DocumentPage, InvoiceType, InvoiceTypeVersion
from app.pipeline.pages import document_text, load_pages, page_images, page_labels
from app.pipeline.save import save_invoice
from app.registry.seed import fallback_key
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

PROMPT_DIR = Path("types") / "generic" / "v2"
PROMPT_VERSION = "types/generic/v2"
SCHEMA_NAME = "invoice"

# Text-layer caps: higher than triage's, because every line item is needed.
PAGE_TEXT_LIMIT = 12_000
TOTAL_TEXT_LIMIT = 60_000

# When triage can't tell the country, the printed currency usually can.
CURRENCY_REGIONS = {"AED": "AE", "INR": "IN"}

GENERAL_CATEGORY = "general"

_LAYER_PREFIX = "Category layer: "
_LAYER_SUFFIX = " Joined to the invoice base"


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str
    document_text: str
    repair: str
    no_region: str  # stands in for region rules when the country has none
    part_label: str  # before each image of photos or tiles that may overlap
    page_label: str  # before each PDF page, or a single image


@dataclass(frozen=True)
class Plan:
    """What one document is extracted with."""

    category: str | None  # the category layer used, or None for base only
    region: str | None  # the region whose rules are in the prompt
    system: str
    schema: JsonSchema


@cache
def load_prompt(schemas_path: Path) -> Prompt:
    """The generic prompt files in `<schemas_path>/types/generic/v2/`."""
    folder = schemas_path / PROMPT_DIR
    try:
        return Prompt(
            system=(folder / "prompt.md").read_text(encoding="utf-8").strip(),
            user=(folder / "user.md").read_text(encoding="utf-8").strip(),
            document_text=(folder / "document_text.md").read_text(encoding="utf-8").strip(),
            repair=(folder / "repair.md").read_text(encoding="utf-8").strip(),
            no_region=(folder / "no_region.md").read_text(encoding="utf-8").strip(),
            part_label=(folder / "part_label.md").read_text(encoding="utf-8").strip(),
            page_label=(folder / "page_label.md").read_text(encoding="utf-8").strip(),
        )
    except OSError as exc:
        raise LLMConfigError(
            f"could not read the extraction prompt in {folder} ({type(exc).__name__}); "
            "check SCHEMAS_PATH"
        ) from None


def region_of(triage: dict[str, Any]) -> str | None:
    """The region whose rules apply: triage's country, else the one its currency implies."""
    country = triage.get("country")
    if isinstance(country, str) and country.upper() in REGIONS:
        return country.upper()
    if country is None:
        return CURRENCY_REGIONS.get(str(triage.get("currency") or "").upper())
    return None


def category_text(name: str, layer: JsonSchema) -> str:
    """`grocery: Supermarket and grocery receipts. …` from a layer's description."""
    description = str(layer.get("description") or "")
    description = description.removeprefix(_LAYER_PREFIX).split(_LAYER_SUFFIX)[0].strip()
    return f"{name}: {description}" if description else name


def plan_for(schemas_path: Path, prompt: Prompt, triage: dict[str, Any]) -> Plan:
    """The schema and filled-in system prompt for a document triage described."""
    category = triage.get("category")
    layer = load_category(schemas_path, category) if category in CATEGORIES else None
    region = region_of(triage)
    rules = load_region_rules(schemas_path, region) if region else None
    system = prompt.system.replace(
        "{category}",
        category_text(category, layer) if layer is not None and category else GENERAL_CATEGORY,
    ).replace("{region_rules}", rules or prompt.no_region)
    return Plan(
        category=category if layer is not None else None,
        region=region if rules else None,
        system=system,
        schema=compose_schema(load_base(schemas_path), layer),
    )


def fallback_version_id(db: Session, plan: Plan) -> uuid.UUID | None:
    """The registry version of the generic fallback this plan uses, if it has been seeded."""
    if plan.region is None:
        return None
    key = fallback_key(plan.region, plan.category or GENERAL_CATEGORY)
    return db.scalar(
        select(InvoiceTypeVersion.id)
        .join(InvoiceType, InvoiceType.id == InvoiceTypeVersion.type_id)
        .where(InvoiceType.key == key, InvoiceTypeVersion.source == PROMPT_VERSION)
    )


def build_request(
    prompt: Prompt, pages: list[DocumentPage], storage: Storage
) -> tuple[list[ChatMessage], list[ImageInput]]:
    """The user message and the page images, each after its label, for one document."""
    images = page_images(pages, storage, page_labels(pages, prompt.part_label, prompt.page_label))
    content = prompt.user.replace("{page_count}", str(len(pages)))
    text = document_text(
        pages, prompt.document_text, page_limit=PAGE_TEXT_LIMIT, total_limit=TOTAL_TEXT_LIMIT
    )
    if text is not None:
        content = f"{content}\n\n{text}"
    return [{"role": "user", "content": content}], images


def check_model(data: dict[str, Any]) -> None:
    """Raise `SchemaValidationError` if the answer doesn't load into `InvoiceExtraction`.

    The message has paths and error types only: Pydantic's own messages quote the input.
    """
    try:
        InvoiceExtraction.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'/'.join(str(p) for p in e['loc']) or '<root>'} fails '{e['type']}'"
            for e in exc.errors()[:10]
        )
        raise SchemaValidationError(f"{SCHEMA_NAME}: {problems}") from None


def repair_message(prompt: Prompt, error: SchemaValidationError) -> ChatMessage:
    errors = str(error).removeprefix(f"{SCHEMA_NAME}: ")
    lines = "\n".join(f"- {problem}" for problem in errors.split("; "))
    return {"role": "user", "content": prompt.repair.replace("{errors}", lines)}


def take_override(document: Document, stage: Stage) -> Provider | None:
    """The provider an admin picked for this stage's run (S-8.3), taken off the document so it
    applies once. Saved with the stage's commit: a retried task still finds it."""
    overrides = dict(document.llm_override or {})
    provider = overrides.pop(stage.value, None)
    if provider is None:
        return None
    document.llm_override = overrides or None
    if provider not in get_args(Provider):
        log.warning("extract: ignoring unknown provider override on document %s", document.id)
        return None
    log.info("extract: document %s runs on %s, as an admin asked", document.id, provider)
    return cast(Provider, provider)


def extract_document(db: Session, document: Document, storage: Storage | None = None) -> None:
    """The extract stage's work for one document: read it into JSON and store it."""
    storage = storage or get_storage()
    schemas_path = get_settings().schemas_path
    prompt = load_prompt(schemas_path)
    plan = plan_for(schemas_path, prompt, document.triage or {})
    messages, images = build_request(prompt, load_pages(db, document), storage)
    router = get_provider(Stage.EXTRACT, override=take_override(document, Stage.EXTRACT))
    context = CallContext(
        user_id=document.user_id, document_id=document.id, prompt_version=PROMPT_VERSION
    )

    def ask(request: list[ChatMessage]) -> dict[str, Any]:
        data, _ = router.complete_structured(
            plan.system, request, images, plan.schema, SCHEMA_NAME, context=context
        )
        check_model(data)
        return data

    repaired = False
    try:
        data = ask(messages)
    except SchemaValidationError as exc:
        log.info("extract: document %s failed the schema; repairing once", document.id)
        repaired = True
        data = ask([*messages, repair_message(prompt, exc)])

    version_id = fallback_version_id(db, plan)
    document.extraction = {
        "data": data,
        "prompt_version": PROMPT_VERSION,
        "type_version_id": str(version_id) if version_id else None,
        "schema": {"base": BASE_VERSION, "category": plan.category, "region": plan.region},
        "repaired": repaired,
        "provisional": True,  # no type of its own yet (§5.4)
    }
    db.flush()
    save_invoice(db, document)
    log.info(
        "extract: document %s read (category=%s, region=%s, repaired=%s)",
        document.id,
        plan.category,
        plan.region,
        repaired,
    )

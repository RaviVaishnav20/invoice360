"""Extract: an invoice read into structured JSON by the mid-tier model (S-7.2, §4.1 stage 6, §5).

Each invoice is read with the registry type it resolves to (S-10.2, `app.registry.resolve`): a
merchant type such as `amazon.ae.tax_invoice`, or the `generic.{country}.{category}` fallback.
The system prompt is the active version's, filled with the category's description and the region
rules of the document's country. The schema is the base layer joined with the category layer (the
type's category) and the version's extension layer (`compose_schema`). The user message, repair and
label texts are the generic ones in `schemas/types/generic/v4/`. When no type resolves (a country
with no fallback types, or a registry that was never seeded), the generic prompt file is used with
the triage category, and the invoice records no version.

The call gets every page image in page order, plus the text layer of digital PDF pages, wrapped
as document data. Each image is labelled (S-7.5): photos combined into one document, and tiles of a
tall image, are "Part i of n; parts may overlap", and the prompt says to copy overlapping lines
once; PDF pages are "Page i of n". The answer must match the schema (checked by the provider
layer) and load into `InvoiceExtraction` (real dates, amounts that fit NUMERIC(14,2)). If it
doesn't, one repair call is made with the failing paths and rule names (never the values). A
second failure propagates, so the stage gives up and the document becomes `failed`.

The invoice records the version used (`type_version_id`), and is `provisional` unless it was
read with a type of its own (§5.4). A document read with a generic fallback is added to the
`type_proposal` for its intended key (S-11.1, `app.registry.proposals`). Once that proposal has
enough samples, the type generator is queued after this stage commits (S-11.2,
`app.registry.generator`).

The answer is stored whole in `documents.extraction`, with how it was asked for, and saved as the
document's invoice and line items (`app.pipeline.save`, S-7.3) in the same transaction. Running the
stage again makes a new call, overwrites the same column and replaces the invoice's values and line
items; only `llm_calls` gets new rows. The saved line items are then categorised
(`app.categorise`, S-13.2).
"""

import logging
import uuid
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from typing import Any, cast, get_args

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.categorise.service import categorise_invoice
from app.config import Provider, Stage, get_settings
from app.extraction.models import InvoiceExtraction
from app.extraction.schema import (
    BASE_VERSION,
    CATEGORIES,
    CATEGORY_VERSIONS,
    REGIONS,
    compose_schema,
    load_base,
    load_category,
    load_region_rules,
)
from app.llm.base import ChatMessage, ImageInput, JsonSchema, LLMConfigError, SchemaValidationError
from app.llm.router import CallContext, StageRouter, get_provider
from app.models import Document, DocumentPage
from app.pipeline.pages import document_text, load_pages, page_images, page_labels
from app.pipeline.save import save_invoice
from app.products.service import match_invoice
from app.registry.proposals import ready_for_generation, record_sample
from app.registry.resolve import Resolution, resolve_type
from app.statements.save import drop_statement
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

PROMPT_DIR = Path("types") / "generic" / "v4"
PROMPT_VERSION = "types/generic/v4"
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
    prompt_version: str = PROMPT_VERSION
    type_key: str | None = None  # the resolved type, or None when none resolved
    type_version_id: uuid.UUID | None = None
    resolved_by: str | None = None  # exact | alias | fuzzy | fallback
    provisional: bool = True


@cache
def load_prompt(schemas_path: Path) -> Prompt:
    """The generic prompt files in `<schemas_path>/types/generic/v4/`."""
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


def plan_for(
    schemas_path: Path,
    prompt: Prompt,
    triage: dict[str, Any],
    resolution: Resolution | None = None,
) -> Plan:
    """The schema and filled-in system prompt for a document triage described, read with the
    type it resolved to, or with the generic prompt file when none did."""
    category = resolution.category if resolution is not None else triage.get("category")
    layer = load_category(schemas_path, category) if category in CATEGORIES else None
    region = region_of(triage)
    rules = load_region_rules(schemas_path, region) if region else None
    template = resolution.prompt if resolution is not None else prompt.system
    system = template.replace(
        "{category}",
        category_text(category, layer) if layer is not None and category else GENERAL_CATEGORY,
    ).replace("{region_rules}", rules or prompt.no_region)
    schema = compose_schema(
        load_base(schemas_path), layer, resolution.schema_ext if resolution is not None else None
    )
    plan = Plan(
        category=category if layer is not None else None,
        region=region if rules else None,
        system=system,
        schema=schema,
    )
    if resolution is None:
        return plan
    return replace(
        plan,
        prompt_version=resolution.prompt_version,
        type_key=resolution.key,
        type_version_id=resolution.version_id,
        resolved_by=resolution.matched_by.value,
        provisional=resolution.provisional,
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


def read_with_plan(
    router: StageRouter,
    prompt: Prompt,
    plan: Plan,
    messages: list[ChatMessage],
    images: list[ImageInput],
    context: CallContext,
) -> tuple[dict[str, Any], bool]:
    """Ask the model for the document in `plan`'s schema, with one repair call if the answer
    doesn't load. Returns the answer and whether it was repaired. Writes nothing but `llm_calls`.
    Also used by the admin's "Test on sample" (S-10.3)."""

    def ask(request: list[ChatMessage]) -> dict[str, Any]:
        data, _ = router.complete_structured(
            plan.system, request, images, plan.schema, SCHEMA_NAME, context=context
        )
        check_model(data)
        return data

    try:
        return ask(messages), False
    except SchemaValidationError as exc:
        log.info("extract: document %s failed the schema; repairing once", context.document_id)
        return ask([*messages, repair_message(prompt, exc)]), True


def extract_document(db: Session, document: Document, storage: Storage | None = None) -> None:
    """The extract stage's work for one document: read it into JSON and store it."""
    from app.pipeline.contract import drop_contract  # imports this module

    storage = storage or get_storage()
    drop_contract(db, document)  # read as a contract before (S-21.4)
    drop_statement(db, document)  # or as a statement (S-25.2)
    schemas_path = get_settings().schemas_path
    prompt = load_prompt(schemas_path)
    triage = document.triage or {}
    resolution = resolve_type(db, triage)
    plan = plan_for(schemas_path, prompt, triage, resolution)
    messages, images = build_request(prompt, load_pages(db, document), storage)
    router = get_provider(Stage.EXTRACT, override=take_override(document, Stage.EXTRACT))
    context = CallContext(
        user_id=document.user_id, document_id=document.id, prompt_version=plan.prompt_version
    )

    data, repaired = read_with_plan(router, prompt, plan, messages, images, context)

    document.extraction = {
        "data": data,
        "prompt_version": plan.prompt_version,
        "type_key": plan.type_key,
        "type_version_id": str(plan.type_version_id) if plan.type_version_id else None,
        "resolved_by": plan.resolved_by,
        "schema": {
            "base": BASE_VERSION,
            "category": plan.category,
            "category_version": CATEGORY_VERSIONS.get(plan.category or ""),
            "region": plan.region,
        },
        "repaired": repaired,
        "provisional": plan.provisional,  # True until the type has its own version (§5.4)
    }
    db.flush()
    invoice_id = save_invoice(db, document)
    # §4.1 stage 8 (enrich), first part: a category for every line item (S-13.2). Best effort:
    # an AI failure leaves items uncategorised and never fails the stage.
    categorise_invoice(db, document.user_id, invoice_id, document_id=document.id)
    # Second part: a product for every item bought as one (S-19.1); also best effort.
    match_invoice(db, document.user_id, invoice_id, document_id=document.id)
    if resolution is not None and resolution.provisional:
        proposal = record_sample(triage, document.id)  # §5.4: samples for a type of its own
        if proposal is not None and ready_for_generation(proposal):
            from app.registry.generator import queue_after_commit  # imports this module

            queue_after_commit(db, proposal.id)  # S-11.2: once this stage commits
    log.info(
        "extract: document %s read (type=%s by %s, category=%s, region=%s, repaired=%s)",
        document.id,
        plan.type_key,
        plan.resolved_by,
        plan.category,
        plan.region,
        repaired,
    )

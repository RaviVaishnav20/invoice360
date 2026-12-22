"""Contract: a service contract's terms, read instead of an invoice (S-21.4, architecture §4.1).

Triage marks a signed application form, service agreement or plan contract as `contract`, and the
extract stage hands it here (`app.pipeline.tasks`). One call to the mid-tier model reads its terms
with the versioned files in `schemas/contracts/v1/`: the system prompt (filled with the region
rules of the document's country), the schema, and the user message, page labels, document text
and repair texts, as for invoices. An answer that doesn't load into `ContractExtraction` gets one
repair call with the failing paths and rule names (never the values); a second failure propagates,
so the stage gives up and the document becomes `failed`.

The answer is stored in `documents.extraction` and saved as the document's one `contracts` row,
upserted on `document_id`: reading it again updates the same row. The provider is found or created
in `merchants` as an invoice's merchant is (`app.pipeline.save`), so the contract joins that
merchant's subscription. The fee is converted to AED at the rate for the start date. Then the
document goes straight to `processed`. No invoice is made, so nothing is added to spending; an
invoice saved from an earlier reading of the same document is deleted. The other way round, a
document read as an invoice loses the contract an earlier reading saved (`drop_contract`).

Values are document content: never log them.
"""

import datetime as dt
import json
import logging
import uuid
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy import delete, func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import Stage, get_settings
from app.contracts.terms import ContractExtraction, term_end
from app.documents.states import transition
from app.extraction.schema import load_region_rules
from app.fx.convert import to_aed
from app.llm.base import ChatMessage, ImageInput, JsonSchema, LLMConfigError, SchemaValidationError
from app.llm.router import CallContext, StageRouter, get_provider
from app.models import Contract, Document, DocumentPage, DocumentStatus, Invoice
from app.pipeline.extract import region_of, take_override
from app.pipeline.pages import document_text, load_pages, page_images, page_labels
from app.pipeline.save import country_of, find_or_create_merchant
from app.statements.save import drop_statement
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

PROMPT_DIR = Path("contracts") / "v1"
PROMPT_VERSION = "contracts/v1"
SCHEMA_NAME = "contract"
CONTRACT = "contract"

PAGE_TEXT_LIMIT = 12_000
TOTAL_TEXT_LIMIT = 60_000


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
    """The contract prompt files in `<schemas_path>/contracts/v1/`."""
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
            f"could not read the contract prompt in {folder} ({type(exc).__name__}); "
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


def check_model(data: dict[str, Any]) -> ContractExtraction:
    """The answer as `ContractExtraction`, or `SchemaValidationError` with paths and error types
    only (Pydantic's own messages quote the input)."""
    try:
        return ContractExtraction.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'/'.join(str(p) for p in e['loc']) or '<root>'} fails '{e['type']}'"
            for e in exc.errors()[:10]
        )
        raise SchemaValidationError(f"{SCHEMA_NAME}: {problems}") from None


def read_contract(
    router: StageRouter,
    prompt: Prompt,
    system: str,
    messages: list[ChatMessage],
    images: list[ImageInput],
    context: CallContext,
) -> tuple[dict[str, Any], ContractExtraction, bool]:
    """The model's answer, loaded, and whether it took the repair call."""

    def ask(request: list[ChatMessage]) -> tuple[dict[str, Any], ContractExtraction]:
        data, _ = router.complete_structured(
            system, request, images, prompt.schema, SCHEMA_NAME, context=context
        )
        return data, check_model(data)

    try:
        data, terms = ask(messages)
        return data, terms, False
    except SchemaValidationError as exc:
        log.info("contract: document %s failed the schema; repairing once", context.document_id)
        errors = str(exc).removeprefix(f"{SCHEMA_NAME}: ")
        lines = "\n".join(f"- {problem}" for problem in errors.split("; "))
        repair: ChatMessage = {"role": "user", "content": prompt.repair.replace("{errors}", lines)}
        data, terms = ask([*messages, repair])
        return data, terms, True


def contract_values(db: Session, document: Document, terms: ContractExtraction) -> dict[str, Any]:
    """The `contracts` columns for these terms: merchant, AED fee and the end of the term."""
    triage = document.triage or {}
    provider = terms.provider or triage.get("merchant_name")
    merchant_id = (
        find_or_create_merchant(db, provider, country_of(triage, terms.currency), None)
        if isinstance(provider, str)
        else None
    )
    on = terms.start_date or document.created_at.astimezone(dt.UTC).date()
    aed = to_aed(db, terms.fee, terms.currency, on)
    end, estimated = term_end(terms.end_date, terms.start_date, terms.min_term_months)
    return {
        "merchant_id": merchant_id,
        "provider": provider.strip()[:200] if isinstance(provider, str) else None,
        "service": terms.service,
        "plan": terms.plan,
        "fee": terms.fee,
        "currency": terms.currency,
        "fee_period": terms.fee_period,
        "fx_rate": aed.fx_rate,
        "fee_aed": aed.grand_total_aed,
        "start_date": terms.start_date,
        "min_term_months": terms.min_term_months,
        "end_date": end,
        "end_date_estimated": estimated,
        "notice_days": terms.notice_days,
        "auto_renews": terms.auto_renews,
        "early_termination_fee": terms.early_termination_fee,
        "account_last4": terms.account_last4,
    }


def save_contract(
    db: Session, document: Document, terms: ContractExtraction, prompt_version: str
) -> uuid.UUID:
    """Upsert the document's contract; returns its id. Running it again updates the same row."""
    values = {**contract_values(db, document, terms), "prompt_version": prompt_version}
    statement = insert(Contract).values(user_id=document.user_id, document_id=document.id, **values)
    contract_id: uuid.UUID = db.scalars(
        statement.on_conflict_do_update(
            constraint="uq_contracts_document_id", set_={**values, "updated_at": func.now()}
        ).returning(Contract.id)
    ).one()
    return contract_id


def drop_contract(db: Session, document: Document) -> None:
    """Delete the contract an earlier reading of this document saved, if any: it is being read as
    an invoice now."""
    db.execute(delete(Contract).where(Contract.document_id == document.id))


def extract_contract(db: Session, document: Document, storage: Storage | None = None) -> None:
    """The extract stage's work for a contract: read its terms, save them, and finish the
    document as `processed` with no invoice."""
    storage = storage or get_storage()
    schemas_path = get_settings().schemas_path
    prompt = load_prompt(schemas_path)
    system = system_prompt(schemas_path, prompt, document.triage or {})
    messages, images = build_request(prompt, load_pages(db, document), storage)
    router = get_provider(Stage.EXTRACT, override=take_override(document, Stage.EXTRACT))
    context = CallContext(
        user_id=document.user_id, document_id=document.id, prompt_version=PROMPT_VERSION
    )

    data, terms, repaired = read_contract(router, prompt, system, messages, images, context)

    document.extraction = {"data": data, "prompt_version": PROMPT_VERSION, "repaired": repaired}
    db.flush()
    db.execute(delete(Invoice).where(Invoice.document_id == document.id))
    drop_statement(db, document)  # read as a statement before (S-25.2)
    contract_id = save_contract(db, document, terms, PROMPT_VERSION)
    transition(db, document, DocumentStatus.PROCESSED, {"stage": "extract", "doc_kind": CONTRACT})
    log.info(
        "contract: document %s read as contract %s (repaired=%s)",
        document.id,
        contract_id,
        repaired,
    )

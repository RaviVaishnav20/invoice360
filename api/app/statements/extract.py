"""Read a statement page by page (S-25.2, architecture §9.3).

Each page is its own call to the statement extract model (`Stage.STATEMENT_EXTRACT`). The calls
run in parallel, `STATEMENT_PAGE_CONCURRENCY` at a time, so a long statement takes about as long
as a few pages and no answer is cut short by the output limit.

Each call gets:

- **system:** the statement type's prompt (`resolution.prompt`, e.g. `types/generic_statement/v1`),
  filled with the account type and the statement region rules of its country;
- **schema:** the statement base, account-type and type-extension layers, plus the page layer
  (`compose_statement_schema(page=True)`), which adds the totals printed on that page;
- **user message:** `schemas/statements/extract/v1/user.md`, saying which page of how many this is
  and that a row cut by the page edge is copied only as far as it shows, followed by that page's
  own PDF text layer, wrapped as document data;
- **image:** that page only, labelled "Page i of n".

The answer must load into `StatementPage` (real dates, amounts that fit NUMERIC(14,2), a debit or a
credit per row). If it doesn't, one repair call is made with the failing paths and rule names
(never the values). A second failure, or any AI error, propagates: the remaining pages are
cancelled, and the stage gives up (or is put back on the queue after a rate limit). Page images
and text are loaded before the calls start, so the worker threads never touch the database
session; each call writes its own `llm_calls` row.
"""

import logging
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import Stage, get_settings
from app.extraction.statement_schema import compose_statement_schema, load_statement_region_rules
from app.llm.base import (
    ChatMessage,
    ImageInput,
    JsonSchema,
    LLMConfigError,
    LLMError,
    SchemaValidationError,
)
from app.llm.router import CallContext, StageRouter, get_provider
from app.models import Document
from app.pipeline.extract import take_override
from app.pipeline.pages import document_text, load_pages, page_images
from app.registry.resolve import Resolution
from app.statements.models import StatementPage
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

PROMPT_DIR = Path("statements") / "extract" / "v1"
SCHEMA_NAME = "statement_page"

# Text-layer caps for one page: a full page of rows, with room to spare.
PAGE_TEXT_LIMIT = 16_000


@dataclass(frozen=True)
class Prompt:
    user: str
    page_label: str
    document_text: str
    repair: str
    no_region: str


@dataclass(frozen=True)
class Plan:
    """What every page of one statement is read with."""

    system: str
    schema: JsonSchema
    prompt_version: str


@dataclass(frozen=True)
class PageRequest:
    page_no: int
    messages: list[ChatMessage]
    images: list[ImageInput]


@dataclass(frozen=True)
class PageResult:
    page_no: int
    page: StatementPage
    repaired: bool


@cache
def load_prompt(schemas_path: Path) -> Prompt:
    """The page prompt files in `<schemas_path>/statements/extract/v1/`."""
    folder = schemas_path / PROMPT_DIR
    try:
        return Prompt(
            user=(folder / "user.md").read_text(encoding="utf-8").strip(),
            page_label=(folder / "page_label.md").read_text(encoding="utf-8").strip(),
            document_text=(folder / "document_text.md").read_text(encoding="utf-8").strip(),
            repair=(folder / "repair.md").read_text(encoding="utf-8").strip(),
            no_region=(folder / "no_region.md").read_text(encoding="utf-8").strip(),
        )
    except OSError as exc:
        raise LLMConfigError(
            f"could not read the statement page prompt in {folder} ({type(exc).__name__}); "
            "check SCHEMAS_PATH"
        ) from None


def plan_for(
    schemas_path: Path, prompt: Prompt, resolution: Resolution, account_type: str, country: str
) -> Plan:
    """The filled-in system prompt and the page schema for a statement read with `resolution`."""
    rules = load_statement_region_rules(schemas_path, country)
    system = resolution.prompt.replace("{account_type}", account_type).replace(
        "{region_rules}", rules or prompt.no_region
    )
    schema = compose_statement_schema(schemas_path, account_type, resolution.schema_ext, page=True)
    return Plan(system=system, schema=schema, prompt_version=resolution.prompt_version)


def build_requests(
    prompt: Prompt, db: Session, document: Document, storage: Storage
) -> list[PageRequest]:
    """One request per page, in page order: its message, its text layer and its image."""
    pages = load_pages(db, document)
    count = str(len(pages))
    requests: list[PageRequest] = []
    for number, page in enumerate(pages, 1):
        label = prompt.page_label.replace("{number}", str(number)).replace("{count}", count)
        images = page_images([page], storage, [label])
        content = prompt.user.replace("{number}", str(number)).replace("{count}", count)
        text = document_text(
            [page], prompt.document_text, page_limit=PAGE_TEXT_LIMIT, total_limit=PAGE_TEXT_LIMIT
        )
        if text is not None:
            content = f"{content}\n\n{text}"
        requests.append(PageRequest(number, [{"role": "user", "content": content}], images))
    return requests


def check_page(data: dict[str, object]) -> StatementPage:
    """The answer as a `StatementPage`, or `SchemaValidationError` with paths and error types
    only: Pydantic's own messages quote the input."""
    try:
        return StatementPage.model_validate(data)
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


def read_page(
    router: StageRouter, prompt: Prompt, plan: Plan, request: PageRequest, context: CallContext
) -> PageResult:
    """One page, with one repair call if the answer doesn't load."""

    def ask(messages: list[ChatMessage]) -> StatementPage:
        data, _ = router.complete_structured(
            plan.system, messages, request.images, plan.schema, SCHEMA_NAME, context=context
        )
        return check_page(data)

    try:
        try:
            return PageResult(request.page_no, ask(request.messages), False)
        except SchemaValidationError as exc:
            log.info(
                "statement: document %s page %s failed the schema; repairing once",
                context.document_id,
                request.page_no,
            )
            repaired = ask([*request.messages, repair_message(prompt, exc)])
            return PageResult(request.page_no, repaired, True)
    except LLMError as exc:
        # Our own messages: the provider's codes, never the page's content.
        log.warning(
            "statement: document %s page %s could not be read: %s",
            context.document_id,
            request.page_no,
            exc,
        )
        raise


def extract_pages(
    db: Session,
    document: Document,
    resolution: Resolution,
    account_type: str,
    country: str,
    storage: Storage | None = None,
) -> tuple[list[PageResult], str]:
    """Read every page of `document` in parallel. Returns the pages in page order and the prompt
    version used. Writes nothing but `llm_calls`."""
    settings = get_settings()
    prompt = load_prompt(settings.schemas_path)
    plan = plan_for(settings.schemas_path, prompt, resolution, account_type, country)
    requests = build_requests(prompt, db, document, storage or get_storage())
    router = get_provider(
        Stage.STATEMENT_EXTRACT, override=take_override(document, Stage.STATEMENT_EXTRACT)
    )
    context = CallContext(
        user_id=document.user_id, document_id=document.id, prompt_version=plan.prompt_version
    )
    workers = min(settings.statement_page_concurrency, len(requests))
    executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="statement-page")
    futures: list[Future[PageResult]] = [
        executor.submit(read_page, router, prompt, plan, request, context) for request in requests
    ]
    try:
        results = [future.result() for future in futures]
    except BaseException:
        executor.shutdown(wait=True, cancel_futures=True)  # pages not started are not read
        raise
    executor.shutdown(wait=True)
    return results, plan.prompt_version

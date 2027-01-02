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

Text first (S-34.24, `STATEMENT_TEXT_FIRST`): a digital PDF page with markdown
(`document_pages.markdown`) is read from that alone, with no image: the user message is
`schemas/statements/extract/text/v1/user.md` and the page's markdown in its data wrapper, and
`llm_calls.prompt_version` ends in `+text`. The answer is checked on its own
(`app.statements.checks.check_page_read`). A page that doesn't add up, or gave nothing, is read
again as above, with its image; so is one whose text call was refused or still failed the schema
after its repair. Both calls are logged. Each page records how it was read (`read_from`: `text`,
`image` or `text_then_image`). Scanned pages, photos and screenshots are read as above, and so is
a digital page whose markdown is over `PAGE_TEXT_LIMIT`: its text is never cut (S-36.12).

The answer must load into `StatementPage` (real dates, amounts that fit NUMERIC(14,2), a debit or a
credit per row). If it doesn't, one repair call is made with the failing paths and rule names
(never the values).

One page failing doesn't throw away the others (S-34.23). Every page is waited for, and each answer
is kept as soon as it is read (`statement_page_reads`, in its own transaction, keyed by a hash of
the whole request). Reading again, after a requeue or "Try again", reuses those answers and calls
only the pages that failed; they are deleted once the statement is saved (`forget_page_reads`). An
admin's "reprocess with…" reads every page again with the model asked for. When pages failed:

- any error other than a refusal (a rate limit, a schema failure after the repair, a setup error)
  propagates, the first by page number: the stage is put back on the queue after a rate limit, or
  gives up;
- otherwise the model refused them (after the provider's one retry and the fallback, if set):
  `PagesNotRead`, which the pipeline puts back on the queue like a rate limit, and which names the
  pages when the document finally fails.

One failed page doesn't fail the statement (S-34.31). When some pages were read and the others were
refused or still failed the schema after the repair, the unread pages come back as empty pages
marked `UNREAD`, and the statement is saved from the rest, for the user to retry those pages or
leave them out. Refused pages first put the stage back on the queue, unless this is its last try
(`LAST_TRY`, set by the pipeline after `STATEMENT_REFUSED_REQUEUE_MAX` requeues) or the caller
says pages may be missing (`missing_ok`: the user pressed "Retry page"). A statement none of whose
pages were read fails as before.

Page images and text are loaded before the calls start, so the worker threads never touch the
stage's database session; each call writes its own `llm_calls` row.
"""

import hashlib
import json
import logging
import re
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import Stage, get_settings
from app.db import user_session
from app.extraction.statement_schema import compose_statement_schema, load_statement_region_rules
from app.llm.base import (
    ChatMessage,
    ContentRefused,
    ImageInput,
    JsonSchema,
    LLMConfigError,
    LLMProviderError,
    LLMRefusalError,
    SchemaValidationError,
)
from app.llm.router import CallContext, StageRouter, get_provider
from app.models import Document, StatementPageRead
from app.pipeline.extract import take_override
from app.pipeline.pages import document_text, load_pages, page_images
from app.pipeline.preprocess import DIGITAL
from app.registry.resolve import Resolution
from app.statements.checks import PageVerdict, check_page_read
from app.statements.models import StatementPage
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

PROMPT_DIR = Path("statements") / "extract" / "v1"
TEXT_PROMPT_DIR = Path("statements") / "extract" / "text" / "v1"
SCHEMA_NAME = "statement_page"
# Added to `llm_calls.prompt_version` for a page read from its text.
TEXT_SUFFIX = "+text"
# Any closing tag of the data block, in any case or spacing (S-36.12).
_TEXT_END = re.compile(r"<(\s*/\s*page_text\b)", re.IGNORECASE)

# How a page was read (`statement_page_reads.read_from`, `statements.pages[].read_from`).
FROM_TEXT = "text"
FROM_IMAGE = "image"
FROM_TEXT_THEN_IMAGE = "text_then_image"
# A page that couldn't be read (S-34.31): saved as an empty page, for the user to retry or leave
# out. Never kept in `statement_page_reads`.
UNREAD = "unread"

# Set by the pipeline on a stage's last try for refused pages (S-34.31): pages still refused then
# are left out instead of putting the stage back on the queue.
LAST_TRY: ContextVar[bool] = ContextVar("statement_pages_last_try", default=False)

# Text-layer caps for one page: a full page of rows, with room to spare. A page whose markdown is
# longer is read from its image: cutting the text would drop rows (S-36.12).
PAGE_TEXT_LIMIT = 16_000


@dataclass(frozen=True)
class Prompt:
    user: str
    page_label: str
    document_text: str
    repair: str
    no_region: str


@dataclass(frozen=True)
class TextPrompt:
    user: str
    page_text: str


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
    # Text first (S-34.24): this request is the page's text, and `fallback` its image request.
    fallback: "PageRequest | None" = None

    @property
    def from_text(self) -> bool:
        return self.fallback is not None


@dataclass(frozen=True)
class PageResult:
    page_no: int
    page: StatementPage
    repaired: bool
    read_from: str = FROM_IMAGE


class PagesNotRead(LLMProviderError):
    """The AI model refused some pages of a statement, after its retry and the fallback
    (S-34.23). The pages read are kept; the pipeline puts the stage back on the queue, and when it
    gives up the document fails with `user_reason`."""

    def __init__(self, pages: list[int]) -> None:
        self.pages = sorted(pages)
        super().__init__(f"statement pages {self.pages} refused by the AI model")

    @property
    def user_reason(self) -> str:
        if len(self.pages) == 1:
            return f"Page {self.pages[0]} couldn't be read by the AI model"
        numbers = ", ".join(str(n) for n in self.pages[:-1]) + f" and {self.pages[-1]}"
        return f"Pages {numbers} couldn't be read by the AI model"


def is_refusal(exc: BaseException) -> bool:
    """A page the model refused to read, rather than a call that failed."""
    return isinstance(exc, ContentRefused | LLMRefusalError)


def is_page_failure(exc: BaseException) -> bool:
    """A failure of the page itself (S-34.31): refused, or still failing the schema after the
    repair. Anything else (a rate limit, a provider or setup error) would meet every page."""
    return is_refusal(exc) or isinstance(exc, SchemaValidationError)


@cache
def load_text_prompt(schemas_path: Path) -> TextPrompt:
    """The text-first prompt files in `<schemas_path>/statements/extract/text/v1/`."""
    folder = schemas_path / TEXT_PROMPT_DIR
    try:
        return TextPrompt(
            user=(folder / "user.md").read_text(encoding="utf-8").strip(),
            page_text=(folder / "page_text.md").read_text(encoding="utf-8").strip(),
        )
    except OSError as exc:
        raise LLMConfigError(
            f"could not read the statement text prompt in {folder} ({type(exc).__name__}); "
            "check SCHEMAS_PATH"
        ) from None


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


def text_message(text_prompt: TextPrompt, markdown: str, number: int, count: int) -> ChatMessage:
    """The text-first user message: the instructions, then the page's markdown as data. A closing
    tag in the text is escaped, so the text can't end the data block early. The caller sends only
    markdown within `PAGE_TEXT_LIMIT`; nothing is cut here."""
    body = _TEXT_END.sub(r"&lt;\1", markdown).strip()
    content = text_prompt.user.replace("{number}", str(number)).replace("{count}", str(count))
    wrapped = text_prompt.page_text.replace("{text}", body)
    return {"role": "user", "content": f"{content}\n\n{wrapped}"}


def build_requests(
    prompt: Prompt,
    db: Session,
    document: Document,
    storage: Storage,
    text_prompt: TextPrompt | None = None,
) -> list[PageRequest]:
    """One request per page, in page order: its message, its text layer and its image. With
    `text_prompt` (text first), a digital page with markdown is a text-only request whose
    fallback is that image request."""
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
        request = PageRequest(number, [{"role": "user", "content": content}], images)
        if (
            text_prompt is not None
            and page.pdf_kind == DIGITAL
            and page.markdown
            and len(page.markdown) <= PAGE_TEXT_LIMIT
        ):
            message = text_message(text_prompt, page.markdown, number, len(pages))
            request = PageRequest(number, [message], [], fallback=request)
        requests.append(request)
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


def text_context(context: CallContext) -> CallContext:
    """The context of a text-first call: its prompt version ends in `+text`."""
    version = f"{context.prompt_version or ''}{TEXT_SUFFIX}"[-64:]
    return replace(context, prompt_version=version)


def _read_once(
    router: StageRouter, prompt: Prompt, plan: Plan, request: PageRequest, context: CallContext
) -> PageResult:
    """One request, with one repair call if the answer doesn't load."""

    def ask(messages: list[ChatMessage]) -> StatementPage:
        data, _ = router.complete_structured(
            plan.system, messages, request.images, plan.schema, SCHEMA_NAME, context=context
        )
        return check_page(data)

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


def read_page(
    router: StageRouter,
    prompt: Prompt,
    plan: Plan,
    request: PageRequest,
    context: CallContext,
    account_type: str,
) -> PageResult:
    """One page. Read from its text first when the request is a text one (S-34.24): an answer
    that doesn't add up, or gave nothing, or a text call refused or failing the schema after its
    repair, is followed by the page's image request. A rate limit or a provider error isn't: the
    image call would meet it too, so it propagates and the stage is retried."""
    fallback = request.fallback
    if fallback is None:
        return _read_once(router, prompt, plan, request, context)
    try:
        result = _read_once(router, prompt, plan, request, text_context(context))
    except (ContentRefused, LLMRefusalError, SchemaValidationError) as exc:
        reason = type(exc).__name__
    else:
        verdict = check_page_read(result.page, account_type)
        if verdict in (PageVerdict.OK, PageVerdict.UNCHECKED):
            return replace(result, read_from=FROM_TEXT)
        reason = f"checks {verdict.value}"
    log.info(
        "statement: document %s page %s read from text: %s; reading its image",
        context.document_id,
        request.page_no,
        reason,
    )
    result = _read_once(router, prompt, plan, fallback, context)
    return replace(result, read_from=FROM_TEXT_THEN_IMAGE)


def request_hash(plan: Plan, request: PageRequest) -> str:
    """SHA-256 of everything one page call sends: the same hash means the very same request."""
    digest = hashlib.sha256()
    head = {"system": plan.system, "schema": plan.schema, "messages": request.messages}
    digest.update(json.dumps(head, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    for image in request.images:
        digest.update(f"\0{image.media_type}\0{image.label or ''}\0".encode())
        digest.update(image.data)
    return digest.hexdigest()


def saved_pages(db: Session, document: Document, hashes: dict[int, str]) -> dict[int, PageResult]:
    """The pages of `document` already read with the very same request, by page number."""
    rows = db.scalars(
        select(StatementPageRead).where(StatementPageRead.document_id == document.id)
    ).all()
    found: dict[int, PageResult] = {}
    for row in rows:
        if hashes.get(row.page_no) != row.request_hash:
            continue
        try:
            found[row.page_no] = PageResult(
                row.page_no, check_page(row.answer), row.repaired, row.read_from or FROM_IMAGE
            )
        except SchemaValidationError:
            continue  # the page model changed since: read it again
    return found


def keep_page(
    user_id: uuid.UUID,
    document_id: uuid.UUID,
    prompt_version: str,
    digest: str,
    result: PageResult,
) -> None:
    """Save one page's answer in its own transaction, so it outlives a stage that fails. A lost
    row only means the page is read again."""
    try:
        with user_session(user_id) as db:
            db.execute(
                delete(StatementPageRead).where(
                    StatementPageRead.document_id == document_id,
                    StatementPageRead.page_no == result.page_no,
                )
            )
            db.add(
                StatementPageRead(
                    user_id=user_id,
                    document_id=document_id,
                    page_no=result.page_no,
                    prompt_version=prompt_version,
                    request_hash=digest,
                    answer=result.page.model_dump(mode="json"),
                    repaired=result.repaired,
                    read_from=result.read_from,
                )
            )
            db.commit()
    except SQLAlchemyError as exc:
        log.error(
            "statement: could not keep page %s of document %s (%s)",
            result.page_no,
            document_id,
            type(exc).__name__,
        )


def forget_page_reads(db: Session, document: Document) -> None:
    """Delete the kept page answers of `document`, once its statement is saved."""
    db.execute(delete(StatementPageRead).where(StatementPageRead.document_id == document.id))


def extract_pages(
    db: Session,
    document: Document,
    resolution: Resolution,
    account_type: str,
    country: str,
    storage: Storage | None = None,
    *,
    missing_ok: bool = False,
) -> tuple[list[PageResult], str]:
    """Read every page of `document` in parallel. Returns the pages in page order and the prompt
    version used; a page that couldn't be read is an empty page marked `UNREAD` (S-34.31).
    Writes nothing but `llm_calls`."""
    settings = get_settings()
    prompt = load_prompt(settings.schemas_path)
    plan = plan_for(settings.schemas_path, prompt, resolution, account_type, country)
    text_prompt = load_text_prompt(settings.schemas_path) if settings.statement_text_first else None
    requests = build_requests(prompt, db, document, storage or get_storage(), text_prompt)
    override = take_override(document, Stage.STATEMENT_EXTRACT)
    router = get_provider(Stage.STATEMENT_EXTRACT, override=override)
    context = CallContext(
        user_id=document.user_id, document_id=document.id, prompt_version=plan.prompt_version
    )
    hashes = {r.page_no: request_hash(plan, r) for r in requests}
    # "Reprocess with…" reads every page with the model asked for.
    done = {} if override is not None else saved_pages(db, document, hashes)
    todo = [r for r in requests if r.page_no not in done]
    if done:
        log.info(
            "statement: document %s reuses %d of %d pages already read",
            document.id,
            len(done),
            len(requests),
        )

    def read_and_keep(request: PageRequest) -> PageResult:
        result = read_page(router, prompt, plan, request, context, account_type)
        keep_page(
            document.user_id, document.id, plan.prompt_version, hashes[request.page_no], result
        )
        return result

    failures: list[tuple[int, Exception]] = []
    if todo:
        workers = min(settings.statement_page_concurrency, len(todo))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="statement-page") as pool:
            futures: list[tuple[int, Future[PageResult]]] = [
                (request.page_no, pool.submit(read_and_keep, request)) for request in todo
            ]
            for page_no, future in futures:
                try:
                    done[page_no] = future.result()
                except Exception as exc:  # noqa: BLE001 - re-raised below, after every page
                    failures.append((page_no, exc))
    if failures:
        error = _failure(
            document, failures, read=len(done), missing_ok=missing_ok or LAST_TRY.get()
        )
        if error is not None:
            raise error
        for page_no, _ in failures:
            done[page_no] = PageResult(page_no, StatementPage(), False, read_from=UNREAD)
    return [done[r.page_no] for r in requests], plan.prompt_version


def _failure(
    document: Document, failures: list[tuple[int, Exception]], *, read: int, missing_ok: bool
) -> Exception | None:
    """The error to raise when pages failed, or None to save the statement without them
    (S-34.31). An error that isn't a page's own (a rate limit, a provider or setup error), the first
    by page number. With no page read: `PagesNotRead` when every failed page was refused, else the
    first schema failure. With some read: `PagesNotRead` for refused pages that may go through on
    a later try, unless pages may be missing."""
    pages = [page_no for page_no, _ in failures]
    for page_no, exc in failures:
        if not is_page_failure(exc) or (not read and not is_refusal(exc)):
            log.warning(
                "statement: document %s page %s failed (%s); %d page(s) failed in all",
                document.id,
                page_no,
                type(exc).__name__,
                len(failures),
            )
            return exc
    refused = [page_no for page_no, exc in failures if is_refusal(exc)]
    if not read or (refused and not missing_ok):
        log.warning("statement: document %s pages %s refused by the AI model", document.id, refused)
        return PagesNotRead(refused)
    log.warning(
        "statement: document %s saved without pages %s (%s)",
        document.id,
        pages,
        ", ".join(sorted({type(exc).__name__ for _, exc in failures})),
    )
    return None

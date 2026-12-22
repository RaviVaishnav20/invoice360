"""Which account a statement is for: one small-model call (S-25.1, architecture §9.1).

The call gets the statement's first `IDENTIFY_PAGES` pages, plus their text layer (capped, and
wrapped as document data so text in a PDF can't pose as instructions). It returns the bank, the
kind of account, the last 4 digits, the currency and a card's member. The prompt, user message and
schema are the versioned files in `schemas/statements/identify/v1/`.

The answer is checked again in code: a "last 4" that isn't exactly four digits, an account type or
currency outside the schema, is dropped (null), so a model that ignores the schema can never put a
longer number into an account.
"""

import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import Stage, get_settings
from app.llm.base import ChatMessage, ImageInput, JsonSchema, LLMConfigError
from app.llm.router import CallContext, get_provider
from app.models import AccountType, Document, DocumentPage
from app.pipeline.pages import document_text, load_pages, page_images
from app.storage import Storage, get_storage

PROMPT_DIR = Path("statements") / "identify" / "v1"
PROMPT_VERSION = "statements/identify/v1"
SCHEMA_NAME = "statement_identify"

IDENTIFY_PAGES = 2  # the account is named on the first page; a second one covers a cover sheet
PAGE_TEXT_LIMIT = 4_000
TOTAL_TEXT_LIMIT = 8_000

_LAST4 = re.compile(r"^[0-9]{4}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_ACCOUNT_TYPES = frozenset(t.value for t in AccountType)


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str
    document_text: str
    schema: JsonSchema


@dataclass(frozen=True)
class StatementHeader:
    """What the statement says about its account. Any field may be None."""

    bank: str | None
    account_type: str | None  # an `AccountType` value
    last4: str | None
    currency: str | None
    card_member: str | None

    def as_dict(self) -> dict[str, Any]:
        """Stored in `documents.extraction`: no more than the account row itself holds."""
        return {
            "bank": self.bank,
            "account_type": self.account_type,
            "last4": self.last4,
            "currency": self.currency,
        }


@cache
def load_prompt(schemas_path: Path) -> Prompt:
    """The identify prompt files in `<schemas_path>/statements/identify/v1/`."""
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
            f"could not read the statement identify prompt in {folder} ({type(exc).__name__}); "
            "check SCHEMAS_PATH"
        ) from None


def build_request(
    prompt: Prompt, pages: list[DocumentPage], storage: Storage
) -> tuple[list[ChatMessage], list[ImageInput]]:
    """The user message and page images: the first `IDENTIFY_PAGES` pages only."""
    first = pages[:IDENTIFY_PAGES]
    images = page_images(first, storage)
    content = prompt.user.replace("{page_count}", str(len(first)))
    text = document_text(
        first, prompt.document_text, page_limit=PAGE_TEXT_LIMIT, total_limit=TOTAL_TEXT_LIMIT
    )
    if text is not None:
        content = f"{content}\n\n{text}"
    return [{"role": "user", "content": content}], images


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value[:limit] or None


def parse_header(result: dict[str, Any]) -> StatementHeader:
    """The model's answer, with anything outside the schema dropped."""
    last4 = result.get("account_last4")
    account_type = result.get("account_type")
    currency = result.get("currency")
    return StatementHeader(
        bank=_text(result.get("bank"), 100),
        account_type=account_type if account_type in _ACCOUNT_TYPES else None,
        last4=last4 if isinstance(last4, str) and _LAST4.match(last4) else None,
        currency=currency if isinstance(currency, str) and _CURRENCY.match(currency) else None,
        card_member=_text(result.get("card_member"), 100),
    )


def identify_statement(
    db: Session, document: Document, storage: Storage | None = None
) -> StatementHeader:
    """Ask the small model which account `document` is for. An AI error propagates, so the stage
    gives up and the document becomes `failed`."""
    storage = storage or get_storage()
    prompt = load_prompt(get_settings().schemas_path)
    messages, images = build_request(prompt, load_pages(db, document), storage)
    result, _ = get_provider(Stage.STATEMENT_IDENTIFY).complete_structured(
        prompt.system,
        messages,
        images,
        prompt.schema,
        SCHEMA_NAME,
        context=CallContext(
            user_id=document.user_id, document_id=document.id, prompt_version=PROMPT_VERSION
        ),
    )
    return parse_header(result)

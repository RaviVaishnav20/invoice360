"""Map a new spreadsheet layout: one AI call (S-25.4, architecture §9.3).

A CSV or Excel statement whose header has no saved layout (`app.statements.layout`) is shown to
the statement columns model (`Stage.STATEMENT_COLUMNS`): its first `SHOWN_ROWS` rows as text, each
cell numbered, wrapped as document data so a cell can't pose as instructions. No image. The prompt,
user message, repair message and schema are the versioned files in
`schemas/statements/columns/v1/`.

The answer is turned into a `Layout` and tried on the whole file (`read_rows`). If it doesn't
load, or doesn't read every row, one repair call is made, naming the problem (a field and a row
number, never a value). A second failure raises `MappingFailed`; an AI error propagates, so the
stage gives up (or goes back on the queue after a rate limit).
"""

import json
import logging
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import Stage, get_settings
from app.llm.base import ChatMessage, JsonSchema, LLMConfigError
from app.llm.router import CallContext, get_provider
from app.models import Document
from app.statements.layout import Layout, LayoutMismatch, ReadTable, read_rows
from app.statements.tabular import Row, cell_text, fingerprint, header_names, is_header

log = logging.getLogger(__name__)

PROMPT_DIR = Path("statements") / "columns" / "v1"
PROMPT_VERSION = "statements/columns/v1"
SCHEMA_NAME = "statement_columns"

SHOWN_ROWS = 40
CELL_CHARS = 80
_TABLE_END = "</document_table>"


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str
    document_table: str
    repair: str
    schema: JsonSchema


class NotAStatement(Exception):
    """The model says the file isn't a bank or card statement."""


class MappingFailed(Exception):
    """No mapping read the file, even after the repair call. The message names the problem,
    never a value."""


@dataclass(frozen=True)
class Mapped:
    layout: Layout
    header_index: int
    read: ReadTable
    repaired: bool


@cache
def load_prompt(schemas_path: Path) -> Prompt:
    """The columns prompt files in `<schemas_path>/statements/columns/v1/`."""
    folder = schemas_path / PROMPT_DIR
    try:
        return Prompt(
            system=(folder / "prompt.md").read_text(encoding="utf-8").strip(),
            user=(folder / "user.md").read_text(encoding="utf-8").strip(),
            document_table=(folder / "document_table.md").read_text(encoding="utf-8").strip(),
            repair=(folder / "repair.md").read_text(encoding="utf-8").strip(),
            schema=json.loads((folder / "schema.json").read_text(encoding="utf-8")),
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise LLMConfigError(
            f"could not read the statement columns prompt in {folder} ({type(exc).__name__}); "
            "check SCHEMAS_PATH"
        ) from None


def render_rows(table: list[Row]) -> str:
    """The first `SHOWN_ROWS` rows as numbered lines: `row 3: [1] Date | [2] Description`."""
    lines: list[str] = []
    for number, row in enumerate(table[:SHOWN_ROWS], start=1):
        cells = [
            f"[{column}] {cell_text(cell)[:CELL_CHARS]}".rstrip()
            for column, cell in enumerate(row, start=1)
        ]
        line = f"row {number}: {' | '.join(cells)}" if cells else f"row {number}:"
        lines.append(line.replace(_TABLE_END, ""))
    return "\n".join(lines)


def build_messages(prompt: Prompt, table: list[Row]) -> list[ChatMessage]:
    shown = min(len(table), SHOWN_ROWS)
    content = prompt.user.replace("{row_count}", str(shown)).replace(
        "{total_rows}", str(len(table))
    )
    data = prompt.document_table.replace("{rows}", render_rows(table))
    return [{"role": "user", "content": f"{content}\n\n{data}"}]


def _column(value: Any) -> int | None:
    """A 1-based column number from the answer as a 0-based index; None when not given."""
    return value - 1 if isinstance(value, int) and not isinstance(value, bool) else None


def to_layout(result: dict[str, Any], table: list[Row]) -> tuple[Layout, int]:
    """The answer as a `Layout` and the header row's index. Raises `MappingFailed`."""
    header_row = result.get("header_row")
    if not isinstance(header_row, int) or not 1 <= header_row <= min(len(table), SHOWN_ROWS):
        raise MappingFailed("header row")
    index = header_row - 1
    header = table[index]
    if not is_header(header):
        raise MappingFailed("header row")
    columns = result.get("columns") or {}
    description = [
        c for c in (_column(v) for v in columns.get("description") or []) if c is not None
    ]
    try:
        layout = Layout(
            fingerprint=fingerprint(header),
            header=header_names(header),
            bank=result.get("bank"),
            country=result.get("country"),
            account_type=result.get("account_type"),
            currency=result.get("currency"),
            date=_column(columns.get("date")) if columns.get("date") is not None else -1,
            posting_date=_column(columns.get("posting_date")),
            description=description,
            reference=_column(columns.get("reference")),
            debit=_column(columns.get("debit")),
            credit=_column(columns.get("credit")),
            amount=_column(columns.get("amount")),
            marker=_column(columns.get("marker")),
            balance=_column(columns.get("balance")),
            date_format=result.get("date_format") or "",
            negative_means=result.get("negative_amount_means") or "debit",
            debit_markers=result.get("debit_markers") or [],
            credit_markers=result.get("credit_markers") or [],
            last4_column=_column(columns.get("account_number")),
            last4_label=result.get("account_number_label"),
            prompt_version=PROMPT_VERSION,
        )
    except ValidationError as exc:
        fields = sorted({".".join(str(p) for p in e["loc"]) or e["type"] for e in exc.errors()})
        raise MappingFailed(f"fields {', '.join(fields)}") from None
    return layout, index


def try_layout(result: dict[str, Any], table: list[Row]) -> Mapped:
    """The answer, tried on the whole table. Raises `NotAStatement` or `MappingFailed`."""
    if result.get("is_statement") is not True:
        raise NotAStatement
    layout, index = to_layout(result, table)
    try:
        read = read_rows(layout, table, index)
    except LayoutMismatch as exc:
        raise MappingFailed(str(exc)) from None
    return Mapped(layout, index, read, repaired=False)


def map_columns(db: Session, document: Document, table: list[Row]) -> Mapped:
    """Ask the model how `table` is laid out, with one repair call. Raises `NotAStatement` or
    `MappingFailed`; an AI error propagates."""
    prompt = load_prompt(get_settings().schemas_path)
    messages = build_messages(prompt, table)
    provider = get_provider(Stage.STATEMENT_COLUMNS)
    context = CallContext(
        user_id=document.user_id, document_id=document.id, prompt_version=PROMPT_VERSION
    )

    def ask(conversation: list[ChatMessage]) -> dict[str, Any]:
        result, _ = provider.complete_structured(
            prompt.system, conversation, [], prompt.schema, SCHEMA_NAME, context=context
        )
        return result

    try:
        return try_layout(ask(messages), table)
    except MappingFailed as exc:
        log.info("columns: document %s: the mapping failed (%s); repairing once", document.id, exc)
        problem = prompt.repair.replace("{problem}", str(exc))
        repair: ChatMessage = {"role": "user", "content": problem}
        mapped = try_layout(ask([*messages, repair]), table)
        return Mapped(mapped.layout, mapped.header_index, mapped.read, repaired=True)

"""CSV and Excel statements through the pipeline (S-25.4, architecture §4, §9.3).

A spreadsheet has no page images, so it skips what needs them: preprocessing only checks it reads
as a table, quality has no pages to grade, and the triage stage makes no triage call. Instead,
triage finds its **layout** (`triage_table`):

1. **Saved:** a layout saved for its header (`app.statements.layout.find_known_layout`) reads the
   file by code: no AI call.
2. **New:** otherwise, or when the saved layout no longer reads the file (the bank changed its
   export), one AI call maps the columns (`app.statements.columns`). It is saved on the statement
   type version by the extract stage, once the type is resolved.

The layout and where it came from are kept in `documents.triage` (column numbers and formats, no
values), with the doc kind its account type implies. A file that isn't a bank or card statement,
or whose columns can't be mapped, becomes `failed` with a reason, so it can be replaced.

The extract stage (`app.pipeline.statement.route_statement`) then reads the rows again with that
layout (`read_table_statement`) and goes on as for a PDF: account, type, save, balance checks.
"""

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.documents.filetypes import TABLE_MIMES
from app.documents.states import transition
from app.models import AccountType, Document, DocumentStatus
from app.registry.admin import system_session
from app.statements.columns import PROMPT_VERSION, MappingFailed, NotAStatement, map_columns
from app.statements.identify import StatementHeader
from app.statements.layout import (
    Layout,
    LayoutMismatch,
    ReadTable,
    find_known_layout,
    read_rows,
    save_layout,
)
from app.statements.tabular import Row, TableUnreadable, read_table
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

NOT_A_STATEMENT = "This spreadsheet isn't a bank or card statement - upload the statement export"
COLUMNS_UNREAD = (
    "Couldn't tell which column is which in this spreadsheet - export the statement again"
)
TABLE_UNREADABLE = "Spreadsheet can't be read as a table - export the statement again"

SAVED = "saved"
NEW = "ai"


def is_table(document: Document) -> bool:
    return document.mime in TABLE_MIMES


def load_table(storage: Storage, document: Document) -> list[Row]:
    if document.original_key is None:
        raise TableUnreadable("no_file")
    with storage.open(document.original_key) as handle:
        return read_table(handle.read(), document.mime)


def _fail(db: Session, document: Document, reason: str, code: str) -> None:
    document.rejection_reason = reason
    document.doc_kind = None
    transition(db, document, DocumentStatus.FAILED, {"stage": "triage", "reason": code})


def triage_table(db: Session, document: Document, storage: Storage | None = None) -> None:
    """The triage stage's work for a spreadsheet: find its layout, saved or new."""
    storage = storage or get_storage()
    try:
        table = load_table(storage, document)
    except TableUnreadable as exc:
        log.info("triage: document %s is not a readable table (%s)", document.id, exc.code)
        _fail(db, document, TABLE_UNREADABLE, "table_unreadable")
        return

    layout: Layout | None = None
    header_index = 0
    source = NEW
    known = find_known_layout(db, table)
    if known is not None:
        try:
            read_rows(known.layout, table, known.header_index)
            layout, header_index, source = known.layout, known.header_index, SAVED
        except LayoutMismatch as exc:
            log.info(
                "triage: document %s: the saved layout no longer reads it (%s); mapping again",
                document.id,
                exc,
            )
    repaired = False
    if layout is None:
        try:
            mapped = map_columns(db, document, table)
        except NotAStatement:
            log.info("triage: document %s is a table but not a statement", document.id)
            _fail(db, document, NOT_A_STATEMENT, "not_a_statement")
            return
        except MappingFailed as exc:
            log.info("triage: document %s: no mapping read it (%s)", document.id, exc)
            _fail(db, document, COLUMNS_UNREAD, "columns_unread")
            return
        layout, header_index, repaired = mapped.layout, mapped.header_index, mapped.repaired

    kind = "card_statement" if layout.is_card else "bank_statement"
    document.triage = {
        "is_bill": True,
        "doc_kind": kind,
        "source": "table",
        "country": layout.country,
        "currency": layout.currency,
        "layout": layout.as_json(),
        "header_index": header_index,
        "layout_from": source,
        "layout_version_id": str(known.version_id) if known and source == SAVED else None,
        "layout_repaired": repaired,
        "prompt_version": PROMPT_VERSION if source == NEW else None,
    }
    document.doc_kind = kind
    document.rejection_reason = None
    db.flush()
    log.info("triage: document %s → %s, layout %s", document.id, kind, source)


@dataclass(frozen=True)
class TableStatement:
    """A spreadsheet statement read with its layout, for the extract stage."""

    header: StatementHeader
    layout: Layout
    read: ReadTable
    from_ai: bool


def read_table_statement(document: Document, storage: Storage | None = None) -> TableStatement:
    """Read the rows again with the layout triage found. Raises `LayoutMismatch` or
    `TableUnreadable` (the file changed under it, which a stage failure reports)."""
    storage = storage or get_storage()
    triage: dict[str, Any] = document.triage or {}
    layout = Layout.model_validate(triage["layout"])
    read = read_rows(layout, load_table(storage, document), int(triage.get("header_index", 0)))
    header = StatementHeader(
        bank=layout.bank,
        account_type=layout.account_type
        if layout.account_type in {t.value for t in AccountType}
        else None,
        last4=read.last4,
        currency=layout.currency,
        card_member=None,
    )
    return TableStatement(header, layout, read, from_ai=triage.get("layout_from") == NEW)


def remember_layout(layout: Layout, version_id: uuid.UUID, country: str | None) -> None:
    """Save a new layout on the type version the statement resolved to, so the bank's next file
    is read without AI. Its own unscoped session: the registry is written only by the system."""
    if layout.country is None and country is not None:
        layout = layout.model_copy(update={"country": country})
    with system_session() as db:
        save_layout(db, version_id, layout)
        db.commit()
    log.info("statement: saved a %s layout on type version %s", layout.bank, version_id)

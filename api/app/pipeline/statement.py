"""The statement route: which account a statement is for, its type and its rows (S-25.1, S-25.2,
architecture §4, §9.1, §9.3).

Triage sends a bank or card statement on to the extract stage, which hands it here
(`app.pipeline.tasks`):

1. **Identify** (`app.statements.identify`): one small-model call on the first pages gives the
   bank, kind of account, last 4 digits, currency and card member.
2. **Match the account** (`app.statements.accounts`): one of the user's accounts with the same bank
   and last 4, or one added from the statement (with a notification), or none.
3. **Resolve the type** (`app.registry.resolve.resolve_statement_type`): the account's own type,
   then a bank type of that account type, then `generic.{cc}.{bank_account|credit_card}`. The
   account remembers the type it resolved to (`accounts.type_key`) when it had none.
4. **Propose:** read with a generic fallback, the statement is a sample for its bank's own type
   (`app.registry.proposals.record_statement_sample`).
5. **Read the rows** (S-25.2): every page in parallel (`app.statements.extract`), joined and
   repaired across page breaks (`app.statements.merge`), and saved as the document's statement and
   its transactions (`app.statements.save`).

The document stores its account (`documents.account_id`), and `documents.extraction` holds the
header (bank, kind, last 4, currency), the type and version, how each was found, the prompt
versions, and how many pages and rows were read (never the rows). The document ends `processed`
with a note naming its account and the number of transactions read. A statement with no type for
its country (only AE and IN have them) is finished with no rows. An invoice or contract saved from
an earlier reading of the same document is deleted.

Running the stage again makes new calls and replaces the statement's values and transactions: it
finds the account it added the first time, so no second account or notification is made.
"""

import logging
from typing import Any

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.documents.states import transition
from app.extraction.statement_schema import statement_account_type
from app.models import AccountType, Contract, Document, DocumentStatus, Invoice
from app.pipeline.save import country_of
from app.registry.proposals import record_statement_sample
from app.registry.resolve import resolve_statement_type
from app.statements.accounts import (
    MatchedHow,
    account_label,
    default_account_type,
    match_account,
)
from app.statements.extract import extract_pages
from app.statements.identify import PROMPT_VERSION, identify_statement
from app.statements.merge import PageCheck, merge_pages
from app.statements.save import drop_statement, save_statement
from app.storage import Storage

log = logging.getLogger(__name__)

UNKNOWN_ACCOUNT = "Couldn't tell which account this statement is for."
NOT_READ = "Its transactions can't be read yet: there is no statement type for its country."


def rows_read(count: int | None) -> str:
    if count is None:
        return NOT_READ
    return f"{count} transaction{'' if count == 1 else 's'} read."


def note(how: MatchedHow, label: str | None, count: int | None) -> str:
    """What the user sees with the processed statement. `count` is None when the rows weren't
    read."""
    if how == MatchedHow.MATCHED and label:
        return f"Matched to {label}. {rows_read(count)}"
    if how == MatchedHow.ADDED and label:
        return f"Added {label} from this statement. {rows_read(count)}"
    return f"{UNKNOWN_ACCOUNT} {rows_read(count)}"


def _was_added(document: Document) -> bool:
    """True when an earlier run of this stage added the document's account."""
    earlier: dict[str, Any] = (document.extraction or {}).get("statement") or {}
    return earlier.get("account_match") == MatchedHow.ADDED.value


def route_statement(db: Session, document: Document, storage: Storage | None = None) -> None:
    """The extract stage's work for a bank or card statement: identify it, match its account,
    resolve its type, read its rows, and finish it as `processed`."""
    triage = document.triage or {}
    header = identify_statement(db, document, storage)
    country = country_of(triage, header.currency or triage.get("currency"))

    match = match_account(db, document.user_id, header, doc_kind=document.doc_kind, country=country)
    account = match.account
    how = match.how
    if (
        how == MatchedHow.MATCHED
        and account is not None
        and account.id == document.account_id
        and _was_added(document)
    ):
        how = MatchedHow.ADDED  # found again on a re-run: this statement still added it

    if account is not None:
        kind = AccountType(account.type)
        bank: str | None = account.bank
        country = account.country
    else:
        kind = (
            AccountType(header.account_type)
            if header.account_type is not None
            else default_account_type(document.doc_kind)
        )
        bank = header.bank
    statement_type = statement_account_type(kind)
    resolution = resolve_statement_type(
        db,
        [header.bank, bank],
        country,
        statement_type,
        account.type_key if account is not None else None,
    )
    # Remember the account's type; a generic one gives way to a bank type found later.
    if (
        account is not None
        and resolution is not None
        and (account.type_key is None or not resolution.provisional)
    ):
        account.type_key = resolution.key

    document.account_id = account.id if account is not None else None
    summary: dict[str, Any] | None = None
    if resolution is not None and country is not None:
        results, page_prompt = extract_pages(
            db, document, resolution, statement_type, country, storage
        )
        merged = merge_pages([r.page for r in results], statement_type)
        save_statement(
            db,
            document,
            merged,
            account=account,
            account_type=statement_type,
            type_key=resolution.key,
            type_version_id=resolution.version_id,
        )
        summary = {
            "pages": len(results),
            "rows": len(merged.rows),
            "repaired": merged.repaired,
            "dropped": merged.dropped,
            "pages_repaired_by_ai": sum(1 for r in results if r.repaired),
            "page_checks": {
                check.value: sum(1 for p in merged.pages if p.check == check) for check in PageCheck
            },
            "prompt_version": page_prompt,
        }
    else:
        drop_statement(db, document)

    document.extraction = {
        "statement": {
            "header": header.as_dict(),
            "account_match": how.value,
            "account_type": statement_type,
            "type_key": resolution.key if resolution else None,
            "type_version_id": str(resolution.version_id) if resolution else None,
            "resolved_by": resolution.matched_by.value if resolution else None,
            "provisional": resolution.provisional if resolution else True,
            "type_prompt_version": resolution.prompt_version if resolution else None,
            "read": summary,
        },
        "prompt_version": PROMPT_VERSION,
    }
    document.rejection_reason = note(
        how,
        account_label(account) if account else None,
        summary["rows"] if summary is not None else None,
    )
    db.flush()
    db.execute(delete(Invoice).where(Invoice.document_id == document.id))
    db.execute(delete(Contract).where(Contract.document_id == document.id))
    transition(
        db,
        document,
        DocumentStatus.PROCESSED,
        {
            "stage": "extract",
            "doc_kind": document.doc_kind,
            "account": how.value,
            "rows": summary["rows"] if summary is not None else None,
        },
    )
    if resolution is None or resolution.provisional:
        record_statement_sample(header.bank or bank, country, statement_type, document.id)
    log.info(
        "statement: document %s → account %s (%s), type %s (%s), %s",
        document.id,
        document.account_id,
        how.value,
        resolution.key if resolution else None,
        resolution.matched_by.value if resolution else None,
        {k: v for k, v in summary.items() if k != "prompt_version"} if summary else "not read",
    )

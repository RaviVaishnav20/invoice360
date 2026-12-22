"""The statement route: which account a statement is for, and its type (S-25.1, architecture §4,
§9.1).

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

The result is stored on the document: `documents.account_id`, and `documents.extraction` holds the
header (bank, kind, last 4, currency), the type and version, how each was found, and the prompt
version. No transactions are read yet (S-25.2), so the document ends `processed` with a note naming
its account, and nothing is added to spending. An invoice or contract saved from an earlier reading
of the same document is deleted.

Running the stage again makes a new call and overwrites the same fields: it finds the account it
added the first time, so no second account or notification is made.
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
from app.statements.identify import PROMPT_VERSION, identify_statement
from app.storage import Storage

log = logging.getLogger(__name__)

NOT_READ_YET = "Transactions are read in a later update."
UNKNOWN_ACCOUNT = "Couldn't tell which account this statement is for."


def note(how: MatchedHow, label: str | None) -> str:
    """What the user sees with the processed statement."""
    if how == MatchedHow.MATCHED and label:
        return f"Matched to {label}. {NOT_READ_YET}"
    if how == MatchedHow.ADDED and label:
        return f"Added {label} from this statement. {NOT_READ_YET}"
    return f"{UNKNOWN_ACCOUNT} {NOT_READ_YET}"


def _was_added(document: Document) -> bool:
    """True when an earlier run of this stage added the document's account."""
    earlier: dict[str, Any] = (document.extraction or {}).get("statement") or {}
    return earlier.get("account_match") == MatchedHow.ADDED.value


def route_statement(db: Session, document: Document, storage: Storage | None = None) -> None:
    """The extract stage's work for a bank or card statement: identify it, match its account,
    resolve its type, and finish it as `processed`."""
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
        },
        "prompt_version": PROMPT_VERSION,
    }
    document.rejection_reason = note(how, account_label(account) if account else None)
    db.flush()
    db.execute(delete(Invoice).where(Invoice.document_id == document.id))
    db.execute(delete(Contract).where(Contract.document_id == document.id))
    transition(
        db,
        document,
        DocumentStatus.PROCESSED,
        {"stage": "extract", "doc_kind": document.doc_kind, "account": how.value},
    )
    if resolution is None or resolution.provisional:
        record_statement_sample(header.bank or bank, country, statement_type, document.id)
    log.info(
        "statement: document %s → account %s (%s), type %s (%s)",
        document.id,
        document.account_id,
        how.value,
        resolution.key if resolution else None,
        resolution.matched_by.value if resolution else None,
    )

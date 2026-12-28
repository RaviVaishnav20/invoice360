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
   its transactions (`app.statements.save`). A PDF joining several statements (a year of monthly
   ones, S-34.7) is cut where the printed period moves on (`split_parts`): each part is joined,
   saved, named, classified and checked as a statement of its own (`statements.part_no`).
6. **Name the merchants** (S-26.1, `app.statements.merchants`): each row's channel and merchant
   from its description, by rules, the global cache, then one batched AI call for the rest.
7. **Classify** (S-26.2, `app.statements.classify`): each row's type (rules, then one batched AI
   call), its category from the type or the merchant, and its first spend status (§10.1).
8. **Check the balances** (S-25.3, `app.statements.review`): every row's running balance and the
   statement's totals. Any failure ends the document `needs_review`, to be fixed on the statement
   review screen.

A CSV or Excel statement (S-25.4, `app.statements.tables`) makes no identify or page calls: its
rows are read with the column layout triage found, which also gives the bank, kind of account,
currency and (when the file shows it) the last 4 digits. When the file shows no account number,
the user's one active account at that bank of that kind is used. A layout the AI mapped for this
file is saved on the resolved type version, so the bank's next file makes no AI call at all. It is
never a sample for a bank type: its layout is all a spreadsheet needs.

The document stores its account (`documents.account_id`), and `documents.extraction` holds the
header (bank, kind, last 4, currency), the type and version, how each was found, the prompt
versions, and how many pages and rows were read (never the rows). The document ends `processed`
(or `needs_review` when a balance check failed) with a note naming its account, the number of
transactions read and what doesn't add up. A statement with no type for
its country (only AE and IN have them) is finished with no rows. An invoice or contract saved from
an earlier reading of the same document is deleted.

Running the stage again makes new calls and replaces the statement's values and transactions: it
finds the account it added the first time, so no second account or notification is made. Only
after a page failed are some answers kept (S-34.23, `app.statements.extract`): the next run reads
just the failed pages, and the kept answers are deleted once the statement is saved.

A page that couldn't be read doesn't fail the statement (S-34.31): it is saved from the other
pages, the unread ones are listed in `read.pages_unread`, and the document ends `needs_review`
with a note naming them. The kept answers stay until no page is unread, so "Retry page"
(`app.documents.fixes.retry_unread_pages`) reads only those pages again, and "Continue without it"
(`skip_unread_pages`) moves them to `read.pages_skipped` and settles the document on its checks.
"""

import logging
from collections import Counter
from typing import Any

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.documents.kinds import SKIPPED
from app.documents.states import transition
from app.extraction.statement_schema import statement_account_type
from app.models import AccountType, Contract, Document, DocumentStatus, Invoice, Statement
from app.pipeline.save import country_of
from app.registry.proposals import record_statement_sample
from app.registry.resolve import resolve_statement_type
from app.statements.accounts import (
    MatchedHow,
    account_label,
    default_account_type,
    match_account,
    only_account_at,
)
from app.statements.checks import Check, Results
from app.statements.classify import classify_statement
from app.statements.extract import (
    FROM_IMAGE,
    FROM_TEXT,
    FROM_TEXT_THEN_IMAGE,
    UNREAD,
    extract_pages,
    forget_page_reads,
)
from app.statements.identify import PROMPT_VERSION, identify_statement
from app.statements.merchants import name_statement
from app.statements.merge import PageCheck, merge_pages, split_parts
from app.statements.review import check_saved, missing_pages, note, settle
from app.statements.save import drop_parts_after, drop_statement, save_statement
from app.statements.tables import TableStatement, is_table, read_table_statement, remember_layout
from app.storage import Storage

log = logging.getLogger(__name__)


def _was_added(document: Document) -> bool:
    """True when an earlier run of this stage added the document's account."""
    earlier: dict[str, Any] = (document.extraction or {}).get("statement") or {}
    return earlier.get("account_match") == MatchedHow.ADDED.value


def route_statement(db: Session, document: Document, storage: Storage | None = None) -> None:
    """The extract stage's work for a bank or card statement: identify it, match its account,
    resolve its type, read its rows, and finish it as `processed`."""
    triage = document.triage or {}
    table: TableStatement | None = None
    if is_table(document):
        table = read_table_statement(document, storage)
        header = table.header
    else:
        header = identify_statement(db, document, storage)
    country = country_of(triage, header.currency or triage.get("currency"))

    match = match_account(db, document.user_id, header, doc_kind=document.doc_kind, country=country)
    account = match.account
    how = match.how
    if table is not None and account is None and header.last4 is None:
        kind = (
            AccountType(header.account_type)
            if header.account_type is not None
            else default_account_type(document.doc_kind)
        )
        account = only_account_at(db, document.user_id, header.bank, statement_account_type(kind))
        if account is not None:
            how = MatchedHow.MATCHED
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
    if triage.get(SKIPPED):
        # The user said "statement" and triage was skipped (S-34.21): its account tells which.
        card = kind == AccountType.CREDIT_CARD
        document.doc_kind = "card_statement" if card else "bank_statement"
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
    statement: Statement | None = None
    checked: Results | None = None
    if resolution is not None and country is not None and table is not None:
        merged = merge_pages([table.read.page], statement_type)
        drop_parts_after(db, document, 1)
        statement = save_statement(
            db,
            document,
            merged,
            account=account,
            account_type=statement_type,
            type_key=resolution.key,
            type_version_id=resolution.version_id,
        )
        summary = {
            "source": "table",
            "rows": len(merged.rows),
            "skipped": table.read.skipped,
            "dropped": merged.dropped,
            "layout": triage.get("layout_from"),
            "prompt_version": triage.get("prompt_version"),
        }
        summary["merchants"] = name_statement(db, statement, document_id=document.id).by_source
        summary["types"] = classify_statement(db, statement, document_id=document.id).by_source
        checked = check_saved(db, statement)
        summary["checks"] = checked.status.value
        if table.from_ai:
            remember_layout(table.layout, resolution.version_id, country)
    elif resolution is not None and country is not None:
        earlier_unread, earlier_skipped = missing_pages(document)
        results, page_prompt = extract_pages(
            db,
            document,
            resolution,
            statement_type,
            country,
            storage,
            # Pages already missing once (S-34.31): "Retry page" reads them once, with no requeue.
            missing_ok=bool(earlier_unread or earlier_skipped),
        )
        missing = [r.page_no for r in results if r.read_from == UNREAD]
        # A page the user left out stays left out when it can't be read again.
        skipped = [n for n in missing if n in earlier_skipped]
        unread = [n for n in missing if n not in earlier_skipped]
        parts = split_parts([r.page for r in results])
        merges = [merge_pages(p.pages, statement_type, p.first_page) for p in parts]
        read_from = {r.page_no: r.read_from for r in results}
        for merged in merges:
            for page_summary in merged.pages:
                page_summary.read_from = read_from.get(page_summary.page_no, FROM_IMAGE)
        drop_parts_after(db, document, len(parts))
        merchants: Counter[str] = Counter()
        types: Counter[str] = Counter()
        statuses: list[str] = []
        for part_no, merged in enumerate(merges, 1):
            statement = save_statement(
                db,
                document,
                merged,
                account=account,
                account_type=statement_type,
                type_key=resolution.key,
                type_version_id=resolution.version_id,
                part_no=part_no,
            )
            merchants.update(name_statement(db, statement, document_id=document.id).by_source)
            types.update(classify_statement(db, statement, document_id=document.id).by_source)
            checked = check_saved(db, statement)
            statuses.append(checked.status.value)
        if not unread:  # saved: the kept page answers are done with (S-34.23)
            forget_page_reads(db, document)
        pages = [page for merged in merges for page in merged.pages]
        summary = {
            "pages": len(results),
            "statements": len(parts),
            "rows": sum(len(m.rows) for m in merges),
            "repaired": sum(m.repaired for m in merges),
            "dropped": sum(m.dropped for m in merges),
            "pages_repaired_by_ai": sum(1 for r in results if r.repaired),
            # S-34.24: pages read from their text, and those read again from their image.
            "pages_from_text": sum(1 for r in results if r.read_from == FROM_TEXT),
            "pages_text_then_image": sum(1 for r in results if r.read_from == FROM_TEXT_THEN_IMAGE),
            # S-34.31: pages that couldn't be read, waiting for "Retry" or "Continue without";
            # and those the user left out.
            "pages_unread": unread,
            "pages_skipped": skipped,
            "page_checks": {
                check.value: sum(1 for p in pages if p.check == check) for check in PageCheck
            },
            "prompt_version": page_prompt,
            "merchants": dict(merchants),
            "types": dict(types),
            # The worst of the statements' checks: failed, else ok, else none.
            "checks": next(
                (c.value for c in (Check.FAILED, Check.OK) if c.value in statuses),
                Check.NONE.value,
            ),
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
        "prompt_version": PROMPT_VERSION if table is None else None,
    }
    db.flush()
    db.execute(delete(Invoice).where(Invoice.document_id == document.id))
    db.execute(delete(Contract).where(Contract.document_id == document.id))
    event = {
        "stage": "extract",
        "doc_kind": document.doc_kind,
        "account": how.value,
        "rows": summary["rows"] if summary is not None else None,
    }
    if statement is not None and checked is not None:
        settle(db, document, statement, checked, event)
    else:
        document.rejection_reason = note(how, account_label(account) if account else None, None)
        transition(db, document, DocumentStatus.PROCESSED, event)
    if table is None and (resolution is None or resolution.provisional):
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

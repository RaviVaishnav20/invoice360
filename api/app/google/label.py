"""The AI quick read of a Gmail review page and its default ticks (S-31.2, architecture §8.3).

After `fetch_page` saves a page, the session's `label_status` is `pending` and
`google.label_page` (on the `llm` queue) makes one `email_label` call for the whole page. Each
email is sent as a short record: sender, subject, date, attachment names, preview text and the
first `BODY_CHARS` characters of its body. Each email gets back its kind, merchant, amount and
currency, one key detail, its order number or PNR (`reference`, v2, S-31.3), a short reason and a
confidence, saved in `mail_messages.ai_label`.

The default tick (`mail_messages.ticked`) follows the §8.3 table:

- an invoice, receipt, subscription renewal or refund is ticked, and so is a flight, hotel or car
  booking that shows a price;
- a payment confirmation is ticked;
- a statement is ticked only when it is from one of the user's own accounts: same bank, and the
  same last 4 digits when the email shows them;
- a wallet top-up, shipping update, boarding pass, OTP, promotion or anything else is not.

Then `app.google.grouping` (S-31.3) sets each email's `group_key` and `markers`, unticks an
email that matches an invoice the user has (or pays one), and leaves only the best email of each
order or PNR ticked. An email the user already decided about keeps its tick. A statement from an
always-process sender is then decided `processed` and its import queued (S-32.2,
`sender_rules.auto_process`): `label_page` returns those emails for the task to queue.

A page of the sync session (S-32.3, `app.google.sync`) goes the same way, except that an
always-process sender's email of any kind is decided `processed`, and the user is notified of the
new emails left to review (and of those imported by a sender rule).

The call is best effort: when it fails the page stays usable without labels (`label_status`
`failed`), and nothing is ticked. Running it twice on the same page changes nothing: the second
run finds the page already `done`.

The quick read counts against the user's AI budget (S-36.7): once this month's cost has reached
it, no call is made and the page is `failed` the same way, for a search the user started as for
sync.

Email contents are personal data: they are never logged, only counts and ids. Amounts stay
strings (two decimals), never floats.
"""

import datetime as dt
import json
import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.budget import service as ai_budget
from app.config import Stage, get_settings
from app.db import user_session
from app.google import grouping, importing, sender_rules
from app.llm.base import JsonSchema, LLMConfigError, LLMError
from app.llm.router import CallContext, get_provider
from app.models import (
    Account,
    AccountStatus,
    DecidedBy,
    Decision,
    LabelStatus,
    MailMessage,
    MailReviewSession,
    SessionKind,
)
from app.notifications.service import notify
from app.passwords.banks import same_bank

log = logging.getLogger(__name__)

PROMPT_DIR = Path("email") / "label" / "v2"
PROMPT_VERSION = "email/label/v2"
SCHEMA_NAME = "email_label"
NEW_EMAILS_LINK = "/email?view=new"
NEW_EMAILS_TYPE = "gmail_new"
BODY_CHARS = 1000  # the most of an email's body text the model sees
SNIPPET_CHARS = 300

TICKED = frozenset({"invoice", "receipt", "subscription_renewal", "refund", "payment_confirmation"})
BOOKINGS = frozenset({"flight_booking", "hotel_booking", "car_booking"})
# Ticked in a search for airline emails, with or without a price (S-34.20).
FLIGHT_PRESET = "airline_emails"
FLIGHT_RECORDS = frozenset({"flight_booking", "boarding_pass"})
STATEMENT = "statement"

_FIELD = re.compile(r"\{(\w+)\}")
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str
    email: str
    schema: JsonSchema

    @property
    def kinds(self) -> frozenset[str]:
        item = self.schema["properties"]["items"]["items"]["properties"]
        return frozenset(item["kind"]["enum"])


@cache
def load_prompt(schemas_path: Path) -> Prompt:
    """The email_label prompt files in `<schemas_path>/email/label/v2/`."""
    folder = schemas_path / PROMPT_DIR
    try:
        return Prompt(
            system=(folder / "prompt.md").read_text(encoding="utf-8").strip(),
            user=(folder / "user.md").read_text(encoding="utf-8").strip(),
            email=(folder / "email.md").read_text(encoding="utf-8").strip(),
            schema=json.loads((folder / "schema.json").read_text(encoding="utf-8")),
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise LLMConfigError(
            f"could not read the email_label prompt in {folder} ({type(exc).__name__}); "
            "check SCHEMAS_PATH"
        ) from None


def _fill(template: str, values: dict[str, str]) -> str:
    """Fill `{name}` fields in one pass, so text inside a value is never filled in again."""
    return _FIELD.sub(lambda m: values.get(m.group(1), m.group(0)), template)


def _short(value: str | None, limit: int) -> str:
    text = _SPACE.sub(" ", value or "").strip()
    return text[:limit] if text else "(none)"


# --- one email's record ------------------------------------------------------------------------


@dataclass(frozen=True)
class Email:
    """What the model sees of one email."""

    from_name: str | None
    from_email: str | None
    subject: str | None
    sent_at: dt.datetime | None
    snippet: str | None
    attachments: list[dict[str, Any]]
    body_text: str | None

    @classmethod
    def of(cls, row: MailMessage) -> "Email":
        return cls(
            from_name=row.from_name,
            from_email=row.from_email,
            subject=row.subject,
            sent_at=row.sent_at,
            snippet=row.snippet,
            attachments=list(row.attachments or []),
            body_text=row.body_text,
        )


def _sender(email: Email) -> str:
    if email.from_name and email.from_email:
        return f"{email.from_name} <{email.from_email}>"
    return email.from_name or email.from_email or "(unknown)"


def _attachments(email: Email) -> str:
    names = []
    for item in email.attachments:
        name = _short(str(item.get("filename") or ""), 100)
        if item.get("encrypted"):
            name += " (password-protected)"
        names.append(name)
    return ", ".join(names) if names else "(none)"


def record(prompt: Prompt, number: int, email: Email) -> str:
    return _fill(
        prompt.email,
        {
            "number": str(number),
            "sender": _short(_sender(email), 200),
            "subject": _short(email.subject, 200),
            "date": email.sent_at.date().isoformat() if email.sent_at else "(unknown)",
            "attachments": _attachments(email),
            "preview": _short(email.snippet, SNIPPET_CHARS),
            "body": _short(email.body_text, BODY_CHARS),
        },
    )


def build_request(prompt: Prompt, emails: Sequence[Email]) -> tuple[str, str]:
    """System prompt and user message for one page; emails are numbered from 1."""
    records = "\n\n".join(record(prompt, n, e) for n, e in enumerate(emails, start=1))
    user = _fill(prompt.user, {"count": str(len(emails)), "emails": records})
    return prompt.system, user


# --- the answer and the default tick -----------------------------------------------------------


def read_answer(prompt: Prompt, answer: dict[str, Any], count: int) -> dict[int, dict[str, Any]]:
    """Email number → its label. Unknown numbers and kinds are dropped; the first answer for an
    email wins. The schema has already checked each field's shape."""
    out: dict[int, dict[str, Any]] = {}
    for entry in answer.get("items", []):
        item = entry.get("item")
        if not isinstance(item, int) or not 1 <= item <= count or item in out:
            continue
        if entry.get("kind") not in prompt.kinds:
            continue
        label = {k: v for k, v in entry.items() if k != "item"}
        if label.get("amount") is None:
            label["currency"] = None
        if label.get("kind") != STATEMENT:
            label["bank"] = None
            label["last4"] = None
        label["prompt_version"] = PROMPT_VERSION
        out[item] = label
    return out


@dataclass(frozen=True)
class OwnAccount:
    bank: str
    last4: str | None


def is_own_statement(label: dict[str, Any], accounts: Sequence[OwnAccount]) -> bool:
    """Whether a statement email is for one of the user's active accounts: the same bank, and the
    same last 4 digits when the email shows them."""
    bank = label.get("bank") or label.get("merchant")
    if not bank:
        return False
    at_bank = [a for a in accounts if same_bank(a.bank, bank)]
    last4 = label.get("last4")
    if last4:
        return any(a.last4 == last4 for a in at_bank)
    return bool(at_bank)


def default_tick(
    label: dict[str, Any] | None, accounts: Sequence[OwnAccount], *, flights: bool = False
) -> bool:
    """The §8.3 default for one email; an email without a label is not ticked. In a search for
    airline emails (`flights`, S-34.20), boarding passes and flight bookings with no price are
    ticked too: they are read as travel records, for the Travel page, and add no spend."""
    if label is None:
        return False
    kind = label.get("kind")
    if kind in TICKED:
        return True
    if flights and kind in FLIGHT_RECORDS:
        return True
    if kind in BOOKINGS:
        return label.get("amount") is not None
    if kind == STATEMENT:
        return is_own_statement(label, accounts)
    return False


# --- the task ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Work:
    ids: list[uuid.UUID]
    emails: list[Email]
    accounts: list[OwnAccount]
    over_budget: bool = False


def _prepare(user_id: uuid.UUID, session_id: uuid.UUID, page: int) -> _Work | None:
    with user_session(user_id) as db:
        session = db.get(MailReviewSession, session_id)
        if (
            session is None
            or session.page_no != page
            or session.label_status != LabelStatus.PENDING
        ):
            return None  # done already, or a newer page replaced it
        rows = list(
            db.scalars(
                select(MailMessage)
                .where(
                    MailMessage.user_id == user_id,
                    MailMessage.session_id == session_id,
                    MailMessage.page_no == page,
                    # A decided email (skipped by hand or by a sender rule, or processed before)
                    # keeps the label it has and isn't sent again (S-31.5).
                    MailMessage.decision.is_(None),
                )
                .order_by(MailMessage.page_position)
            )
        )
        accounts = [
            OwnAccount(a.bank, a.last4)
            for a in db.scalars(
                select(Account).where(
                    Account.user_id == user_id, Account.status == AccountStatus.ACTIVE.value
                )
            )
        ]
        over_budget = bool(rows) and ai_budget.budget_reached(db, user_id)
        return _Work([r.id for r in rows], [Email.of(r) for r in rows], accounts, over_budget)


def _finish(
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    page: int,
    labels: dict[uuid.UUID, dict[str, Any]] | None,
    accounts: Sequence[OwnAccount],
) -> list[uuid.UUID] | None:
    """Save the labels and ticks (or, with `labels` None, mark the page `failed`). Returns the
    emails decided `processed` by a sender rule, or None when the page was finished by another
    run first."""
    with user_session(user_id) as db:
        session = db.get(MailReviewSession, session_id, with_for_update=True)
        if (
            session is None
            or session.page_no != page
            or session.label_status != LabelStatus.PENDING
        ):
            return None
        processed: list[uuid.UUID] = []
        sync = session.kind == SessionKind.SYNC
        if labels is None:
            session.label_status = LabelStatus.FAILED
            session.failed_label_pages = sorted({*session.failed_label_pages, page})
        else:
            rows = db.scalars(
                select(MailMessage).where(
                    MailMessage.user_id == user_id, MailMessage.id.in_(list(labels))
                )
            )
            for row in rows:
                row.ai_label = labels[row.id]
            processed = _group_and_mark(db, user_id, session_id, page, accounts, any_kind=sync)
            session.label_status = LabelStatus.DONE
        if sync:
            _notify_new(db, user_id, session_id, page, labelled=labels is not None)
        db.commit()
    return processed


def _group_and_mark(
    db: Session,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    page: int,
    accounts: Sequence[OwnAccount],
    *,
    any_kind: bool = False,
) -> list[uuid.UUID]:
    """Group keys, markers and ticks for every email of the page (S-31.3); returns the emails a
    sender rule decided `processed` (S-32.2; of any kind with `any_kind`, for sync, S-32.3)."""
    rows = list(
        db.scalars(
            select(MailMessage).where(
                MailMessage.user_id == user_id,
                MailMessage.session_id == session_id,
                MailMessage.page_no == page,
            )
        )
    )
    session = db.get(MailReviewSession, session_id)
    flights = session is not None and session.preset == FLIGHT_PRESET
    dates = [r.sent_at.astimezone(dt.UTC).date() for r in rows if r.sent_at and r.ai_label]
    invoices = grouping.known_invoices(db, user_id, dates)
    for row in rows:
        row.group_key = grouping.group_key(row.ai_label)
        row.markers = grouping.markers(row.ai_label, row.sent_at, row.import_status, invoices)
        if row.decision is None:
            known = grouping.KNOWN.intersection(row.markers)
            row.ticked = default_tick(row.ai_label, accounts, flights=flights) and not known
    leads = grouping.leads(grouping.Member.of(r) for r in rows)
    for row in rows:
        if row.decision is None and leads.get(row.id, row.id) != row.id:
            row.ticked = False
    sender_rules.tick_always_processed(db, user_id, rows, leads)  # S-31.5
    now = dt.datetime.now(dt.UTC)
    decided = sender_rules.auto_process(db, user_id, rows, leads, now, any_kind=any_kind)
    importing.mark_queued(decided)
    return [row.id for row in decided]


def new_emails_message(to_review: int, auto: int) -> tuple[str, str] | None:
    """The title and body of the notification for a sync page, or None when there's no news."""
    if to_review == 0 and auto == 0:
        return None
    verb = "is" if auto == 1 else "are"
    imported = f"{auto} from senders you always process {verb} being imported."
    if to_review == 0:
        return f"Importing {auto} {'bill' if auto == 1 else 'bills'} from Gmail", imported
    title = f"{to_review} new {'bill' if to_review == 1 else 'bills'} in Gmail"
    body = "Review them on the Email tab."
    return title, f"{body} {imported}" if auto else body


def _notify_new(
    db: Session, user_id: uuid.UUID, session_id: uuid.UUID, page: int, *, labelled: bool
) -> None:
    """Tell the user what a sync page brought: the emails to review (ticked by the quick read, or
    every undecided one when it failed) and those a sender rule decided `processed`."""
    rows = db.scalars(
        select(MailMessage).where(
            MailMessage.user_id == user_id,
            MailMessage.session_id == session_id,
            MailMessage.page_no == page,
        )
    ).all()
    to_review = sum(1 for r in rows if r.decision is None and (r.ticked or not labelled))
    auto = sum(
        1
        for r in rows
        if r.decided_by == DecidedBy.SENDER_RULE and r.decision == Decision.PROCESSED
    )
    message = new_emails_message(to_review, auto)
    if message is not None:
        notify(db, user_id, message[0], body=message[1], link=NEW_EMAILS_LINK, type=NEW_EMAILS_TYPE)


def mark_failed(user_id: uuid.UUID, session_id: uuid.UUID, page: int) -> None:
    """The page's quick read won't happen (e.g. it couldn't be queued)."""
    _finish(user_id, session_id, page, None, [])


def label_page(user_id: uuid.UUID, session_id: uuid.UUID, page: int) -> list[uuid.UUID]:
    """Label one saved page and set its default ticks. Never raises for an AI failure: the page is
    marked `failed` instead. The AI call runs with no database transaction open. Returns the
    emails a sender rule decided `processed`, whose import the caller queues."""
    work = _prepare(user_id, session_id, page)
    if work is None:
        return []
    labels: dict[uuid.UUID, dict[str, Any]] = {}
    if work.over_budget:
        log.info("email labels skipped: session=%s page=%d: AI budget reached", session_id, page)
        _finish(user_id, session_id, page, None, work.accounts)
        return []
    if work.emails:
        try:
            prompt = load_prompt(get_settings().schemas_path)
            system, user = build_request(prompt, work.emails)
            answer, _ = get_provider(Stage.EMAIL_LABEL).complete_structured(
                system,
                [{"role": "user", "content": user}],
                [],
                prompt.schema,
                SCHEMA_NAME,
                context=CallContext(user_id=user_id, prompt_version=PROMPT_VERSION),
            )
        except LLMError as exc:
            log.warning(
                "email labels failed: session=%s page=%d emails=%d (%s)",
                session_id,
                page,
                len(work.emails),
                type(exc).__name__,
            )
            _finish(user_id, session_id, page, None, work.accounts)
            return []
        found = read_answer(prompt, answer, len(work.emails))
        labels = {work.ids[n - 1]: label for n, label in found.items()}
    processed = _finish(user_id, session_id, page, labels, work.accounts)
    if processed is not None:
        log.info(
            "email labels saved: session=%s page=%d labelled=%d of %d auto_processed=%d",
            session_id,
            page,
            len(labels),
            len(work.emails),
            len(processed),
        )
    return processed or []

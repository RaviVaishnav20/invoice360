"""Sender rules: always skip, or always process, a sender's emails (S-31.5, architecture §8.3).

A rule names one sender address, lower case. It is applied:

- as each page is saved (`apply_to_page`, from `review.fetch_page`): an always-skip sender's
  undecided emails are decided `skipped` (`decided_by = sender_rule`), so they are hidden and never
  sent to the AI quick read; an always-process sender's are ticked;
- after the quick read sets the default ticks (`tick_always_processed`, from `label`), so the rule
  wins over the AI's kind. It doesn't tick a group member that isn't its group's lead, or an email
  the user already has (`matches_invoice`, `pays_invoice`);
- right away to the user's undecided emails when the rule is set (`set_rule`).

An always-process sender's statement email needs no review (S-32.2, `auto_process`): once the
quick read calls it a statement, it is decided `processed` (`decided_by = sender_rule`) and its
import is queued with no click, so a bank's monthly e-statement imports by itself. Setting the
rule only ticks emails already listed; it doesn't process them. Emails that ongoing sync found
(S-32.3) skip review whatever their kind: `auto_process(..., any_kind=True)`.

An always-process rule applies only to an email whose sender Gmail verified (S-36.7,
`sender_verified`: DMARC pass in Gmail's own `Authentication-Results`). Anyone can write any From
address, so an unverified email from that sender is neither ticked nor processed: it waits for the
user's review like any other. An always-skip rule needs no check: a faked email is only hidden.

Removing an always-skip rule brings back the emails it skipped (`remove_rule`), not those the user
skipped by hand.
"""

import datetime as dt
import uuid
from collections.abc import Iterable, Sequence

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.google import grouping
from app.models import DecidedBy, Decision, MailMessage, SenderRule, SenderRuleKind

MAX_SENDER = 320
STATEMENT = "statement"  # the quick read's kind (`app.google.label.STATEMENT`)


class BadSender(Exception):
    """Not an email address."""


def clean_sender(raw: str) -> str:
    """`raw` as a rule stores it: trimmed and lower case. Raises `BadSender`."""
    sender = raw.strip().lower()
    local, at, domain = sender.partition("@")
    if not at or not local or "." not in domain or len(sender) > MAX_SENDER or " " in sender:
        raise BadSender("Give a sender's email address.")
    return sender


def rules(db: Session, user_id: uuid.UUID) -> dict[str, str]:
    """Sender → rule, for every rule of the user."""
    return {
        r.sender: r.rule
        for r in db.scalars(select(SenderRule).where(SenderRule.user_id == user_id))
    }


def _sender(row: MailMessage) -> str:
    return (row.from_email or "").strip().lower()


def skip(row: MailMessage, now: dt.datetime, by: DecidedBy) -> None:
    row.decision = Decision.SKIPPED
    row.decided_by = by
    row.decided_at = now
    row.ticked = False
    row.body_text = None  # kept only until the user decides


def _leads(db: Session, rows: Sequence[MailMessage]) -> dict[uuid.UUID, uuid.UUID]:
    """Email id → its group's lead, for the pages `rows` are on."""
    pages = {(r.session_id, r.page_no) for r in rows if r.session_id and r.page_no}
    out: dict[uuid.UUID, uuid.UUID] = {}
    for session_id, page_no in pages:
        page = db.scalars(
            select(MailMessage).where(
                MailMessage.session_id == session_id, MailMessage.page_no == page_no
            )
        )
        out |= grouping.leads(grouping.Member.of(m) for m in page)
    return out


def _always_processed(found: dict[str, str], row: MailMessage) -> bool:
    """An always-process sender's email that Gmail verified came from them."""
    return found.get(_sender(row)) == SenderRuleKind.ALWAYS_PROCESS and row.sender_verified


def _tickable(row: MailMessage, leads: dict[uuid.UUID, uuid.UUID]) -> bool:
    return (
        row.decision is None
        and row.sender_verified
        and leads.get(row.id, row.id) == row.id
        and not grouping.KNOWN.intersection(row.markers or [])
    )


def apply_to_page(
    db: Session, user_id: uuid.UUID, rows: Iterable[MailMessage], now: dt.datetime
) -> None:
    """Apply the user's rules to the undecided emails of a page just saved."""
    found = rules(db, user_id)
    if not found:
        return
    for row in rows:
        if row.decision is not None:
            continue
        rule = found.get(_sender(row))
        if rule == SenderRuleKind.ALWAYS_SKIP:
            skip(row, now, DecidedBy.SENDER_RULE)
        elif rule == SenderRuleKind.ALWAYS_PROCESS and row.sender_verified:
            row.ticked = True  # the quick read can't group yet; `tick_always_processed` follows


def tick_always_processed(
    db: Session,
    user_id: uuid.UUID,
    rows: Sequence[MailMessage],
    leads: dict[uuid.UUID, uuid.UUID],
) -> None:
    """After the default ticks: tick the undecided emails of always-process senders."""
    found = rules(db, user_id)
    for row in rows:
        if _always_processed(found, row) and _tickable(row, leads):
            row.ticked = True


def auto_process(
    db: Session,
    user_id: uuid.UUID,
    rows: Sequence[MailMessage],
    leads: dict[uuid.UUID, uuid.UUID],
    now: dt.datetime,
    *,
    any_kind: bool = False,
) -> list[MailMessage]:
    """Decide `processed` the undecided statement emails of always-process senders among `rows`
    (labelled already), or with `any_kind` (new emails from sync) every such email, and return
    them; the caller queues their import and commits."""
    found = rules(db, user_id)
    decided: list[MailMessage] = []
    for row in rows:
        if not _always_processed(found, row) or not _tickable(row, leads):
            continue
        if not any_kind and (row.ai_label or {}).get("kind") != STATEMENT:
            continue
        row.decision = Decision.PROCESSED
        row.decided_by = DecidedBy.SENDER_RULE
        row.decided_at = now
        row.ticked = True
        row.body_text = None
        decided.append(row)
    return decided


def _undecided_from(db: Session, user_id: uuid.UUID, sender: str) -> list[MailMessage]:
    return list(
        db.scalars(
            select(MailMessage)
            .where(MailMessage.user_id == user_id, MailMessage.decision.is_(None))
            .where(func.lower(func.trim(MailMessage.from_email)) == sender)
            .with_for_update()
        )
    )


def set_rule(
    db: Session, user_id: uuid.UUID, sender: str, rule: SenderRuleKind, now: dt.datetime
) -> tuple[SenderRule, list[uuid.UUID]]:
    """Save the rule for `sender` (replacing any other) and apply it to the user's undecided
    emails from them. Returns the rule and the ids of the emails it changed. The caller commits."""
    statement = insert(SenderRule).values(user_id=user_id, sender=sender, rule=rule)
    db.execute(
        statement.on_conflict_do_update(
            constraint="uq_sender_rules_user_id_sender",
            set_={"rule": statement.excluded.rule, "updated_at": now},
        )
    )
    saved = db.scalars(
        select(SenderRule).where(SenderRule.user_id == user_id, SenderRule.sender == sender)
    ).one()
    db.refresh(saved)
    rows = _undecided_from(db, user_id, sender)
    changed: list[uuid.UUID] = []
    if rule == SenderRuleKind.ALWAYS_SKIP:
        for row in rows:
            skip(row, now, DecidedBy.SENDER_RULE)
            changed.append(row.id)
    else:
        leads = _leads(db, rows)
        for row in rows:
            if not row.ticked and _tickable(row, leads):
                row.ticked = True
                changed.append(row.id)
    db.flush()
    return saved, changed


def remove_rule(db: Session, rule: SenderRule) -> list[uuid.UUID]:
    """Delete `rule`. An always-skip rule's skipped emails become undecided again; returns their
    ids. The caller commits."""
    brought_back: list[uuid.UUID] = []
    if rule.rule == SenderRuleKind.ALWAYS_SKIP:
        for row in db.scalars(
            select(MailMessage)
            .where(
                MailMessage.user_id == rule.user_id,
                MailMessage.decision == Decision.SKIPPED,
                MailMessage.decided_by == DecidedBy.SENDER_RULE,
            )
            .with_for_update()
        ):
            if _sender(row) == rule.sender:
                undo_skip(row)
                brought_back.append(row.id)
    db.delete(rule)
    db.flush()
    return brought_back


def undo_skip(row: MailMessage) -> None:
    row.decision = None
    row.decided_by = None
    row.decided_at = None

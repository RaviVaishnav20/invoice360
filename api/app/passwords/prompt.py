"""Asking the user for a document's password when no saved one opens it (S-24.3, architecture §9.2).

A PDF that none of the saved passwords open stops at `password_needed`. The user then types its
password (`submit_password`):

1. It is tried at once, in memory, on the file as stored. A wrong one counts as a try: five per
   document (`MAX_ATTEMPTS`), then only "Replace file" is left. Replacing the file, or opening it,
   starts the count again.
2. With "save", it is saved for the account or bank the user chose (replacing the one there, which
   didn't open it), so next month's file from that bank opens by itself.
3. Without "save", it is handed to the worker once: encrypted with the app key, kept in Redis for
   `app.passwords.one_time.ONE_TIME_TTL_SECONDS` and deleted when read. If the worker reads it too
   late, the document simply asks again.
4. The document goes back to `queued` and the pipeline runs again from the start. The file on disk
   stays encrypted; pages are rendered from it in memory.

The user can also pick one of their saved passwords instead (S-34.5, `open_with_saved`): it is
tried at once in the same way, but one that doesn't open the file costs no try.

The password is never logged, put in an event, returned or sent to an AI. Error messages never
repeat it.
"""

import logging
import uuid
from dataclasses import dataclass

import pymupdf
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.crypto import DecryptionError, decrypt
from app.documents.states import transition
from app.models import Account, Document, DocumentPassword, DocumentStatus
from app.passwords import one_time
from app.passwords.banks import KNOWN_BANKS, bank_from_sender, same_bank
from app.passwords.service import (
    ACCOUNT_OR_BANK,
    MAX_PASSWORD_LENGTH,
    PasswordError,
    Secret,
    checked_secret,
    create_password,
    get_password,
    list_passwords,
    replace_password,
)
from app.passwords.unlock import bank_for
from app.pipeline.tasks import start_pipeline
from app.storage import Storage

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 5

NOT_NEEDED = "This document doesn't need a password."
WRONG_PASSWORD = "That password didn't work. Try again."  # noqa: S105 - a message
TOO_MANY_TRIES = "Too many wrong passwords. Replace the file instead."
ENTER_PASSWORD = "Enter the password."  # noqa: S105 - a message
TOO_LONG = f"Use at most {MAX_PASSWORD_LENGTH} characters."
FILE_UNREADABLE = "The file can't be opened. Replace it instead."
SAVED_DIDNT_OPEN = "That saved password didn't open this file."
SAVED_NOT_FOUND = "Saved password not found."
SAVED_ASKS = 'This one is set to "Ask every time". Enter the password instead.'


class PromptError(Exception):
    """A password that can't be taken, with a message for the user that never repeats it."""


class NotNeeded(PromptError):
    """The document isn't waiting for a password (any more)."""


class WrongPassword(PromptError):
    def __init__(self, attempts_left: int) -> None:
        super().__init__(WRONG_PASSWORD)
        self.attempts_left = attempts_left


class TooManyTries(PromptError):
    """Five wrong passwords: only replacing the file is left."""


class Invalid(PromptError):
    """The request can't be acted on as it is (empty password, bad save choice)."""


class SavedNotFound(PromptError):
    """No saved password with that id for this user."""


class SavedDidntOpen(PromptError):
    """The saved password the user picked doesn't open the file. Costs no try (S-34.5)."""


@dataclass(frozen=True)
class Submission:
    """What the user typed. With `save`, exactly one of `account_id` and `bank`."""

    password: str
    save: bool = False
    account_id: uuid.UUID | None = None
    bank: str | None = None
    hint: str | None = None

    def __repr__(self) -> str:  # never shows the password, even in a traceback
        return (
            f"Submission(save={self.save}, account_id={self.account_id!s}, bank={self.bank!r}, "
            f"hint={self.hint!r})"
        )


@dataclass(frozen=True)
class Prompt:
    """What the password prompt shows for a `password_needed` document. No password in it."""

    bank: str | None  # the bank the file seems to be from
    account_id: uuid.UUID | None  # its account, when the user has exactly one at that bank
    hint: str | None  # the hint saved for that bank, if any
    ask_every_time: bool  # that bank is set to "ask every time": don't offer to save by default
    attempts_left: int


def _sender_bank(document: Document) -> str | None:
    """A well-known bank the email's sender names, for a file from Gmail whose bank isn't one of
    the user's yet (S-34.2), so the prompt can suggest saving the password for it."""
    source = document.source_email or {}
    return bank_from_sender(source.get("from_email"), source.get("from_name"), KNOWN_BANKS)


def prompt_for(db: Session, document: Document) -> Prompt | None:
    """The prompt for `document`, or None when it isn't waiting for a password. `db` must be
    scoped to the document's user."""
    if document.status != DocumentStatus.PASSWORD_NEEDED:
        return None
    attempts_left = max(0, MAX_ATTEMPTS - document.password_attempts)
    bank = bank_for(db, document) or _sender_bank(document)
    if bank is None:
        return Prompt(None, None, None, False, attempts_left)
    accounts = [
        account_id
        for account_id, account_bank in db.execute(
            select(Account.id, Account.bank).where(
                Account.user_id == document.user_id, Account.status == "active"
            )
        ).all()
        if same_bank(account_bank, bank)
    ]
    saved = [
        row for row, row_bank in list_passwords(db, document.user_id) if same_bank(row_bank, bank)
    ]
    hint = next((row.hint for row in saved if row.hint), None)
    return Prompt(
        bank=bank,
        account_id=accounts[0] if len(accounts) == 1 else None,
        hint=hint,
        ask_every_time=any(row.ask_every_time for row in saved),
        attempts_left=attempts_left,
    )


# --- Taking the password ---


def _opens(data: bytes, password: str) -> bool:
    try:
        pdf = pymupdf.open(stream=data, filetype="pdf")
    except (RuntimeError, ValueError):  # the error text can quote the file
        raise Invalid(FILE_UNREADABLE) from None
    with pdf:
        return not pdf.needs_pass or pdf.authenticate(password) > 0


def _existing(db: Session, document: Document, submission: Submission) -> DocumentPassword | None:
    """The saved row for the account or bank the user chose, which didn't open the file."""
    if submission.account_id is not None:
        return db.scalar(
            select(DocumentPassword).where(
                DocumentPassword.user_id == document.user_id,
                DocumentPassword.account_id == submission.account_id,
            )
        )
    bank = " ".join((submission.bank or "").split())
    return db.scalar(
        select(DocumentPassword).where(
            DocumentPassword.user_id == document.user_id,
            func.lower(DocumentPassword.bank) == bank.lower(),
        )
    )


def _secret(submission: Submission) -> Secret:
    return Secret(password=submission.password, hint=submission.hint, ask_every_time=False)


def _save(db: Session, document: Document, submission: Submission) -> None:
    """Save the password for the chosen account or bank, replacing the one there. Commits."""
    secret = _secret(submission)
    try:
        row = _existing(db, document, submission)
        if row is not None:
            replace_password(db, row, secret)
            log.info(
                "password prompt: document %s: replaced saved password %s", document.id, row.id
            )
        else:
            row = create_password(
                db, document.user_id, secret, account_id=submission.account_id, bank=submission.bank
            )
            log.info("password prompt: document %s: saved password %s", document.id, row.id)
    except PasswordError as exc:
        raise Invalid(str(exc)) from None
    # The new row is the one that opened it.
    db.query(DocumentPassword).filter(DocumentPassword.id == row.id).update(
        {DocumentPassword.last_used_at: func.now()}, synchronize_session=False
    )


def submit_password(
    db: Session, storage: Storage, document: Document, submission: Submission
) -> None:
    """Try the password the user typed on `document` and, when it opens it, run the pipeline
    again. `db` is scoped to the document's user.
    Raises `NotNeeded`, `TooManyTries`, `Invalid` or `WrongPassword` (after committing the try)."""
    if not submission.password:
        raise Invalid(ENTER_PASSWORD)
    if len(submission.password) > MAX_PASSWORD_LENGTH:
        raise Invalid(TOO_LONG)
    if submission.save:  # checked first, so a mistake here never costs a try
        if (submission.account_id is None) == (not (submission.bank or "").strip()):
            raise Invalid(ACCOUNT_OR_BANK)
        try:
            checked_secret(_secret(submission))
        except PasswordError as exc:
            raise Invalid(str(exc)) from None
    # One try at a time per document, so the count can't be raced past five.
    db.refresh(document, with_for_update=True)
    if document.status != DocumentStatus.PASSWORD_NEEDED or document.original_key is None:
        raise NotNeeded(NOT_NEEDED)
    if document.password_attempts >= MAX_ATTEMPTS:
        raise TooManyTries(TOO_MANY_TRIES)

    with storage.open(document.original_key) as handle:
        data = handle.read()
    if not _opens(data, submission.password):
        document.password_attempts += 1
        attempts_left = MAX_ATTEMPTS - document.password_attempts
        db.commit()
        log.info(
            "password prompt: document %s: wrong password, %d left", document.id, attempts_left
        )
        raise WrongPassword(attempts_left)

    document.password_attempts = 0
    if submission.save:
        _save(db, document, submission)  # commits; the reset above with it
        db.refresh(document, with_for_update=True)
        if document.status != DocumentStatus.PASSWORD_NEEDED:  # moved while saving
            raise NotNeeded(NOT_NEEDED)
    else:
        one_time.give(document.user_id, document.id, submission.password)
    document.rejection_reason = None
    transition(db, document, DocumentStatus.QUEUED, {"action": "password_given"})
    db.commit()
    log.info("password prompt: document %s opened, saved=%s", document.id, submission.save)
    start_pipeline(document.user_id, document.id)


# --- Picking a saved password (S-34.5) ---


def open_with_saved(
    db: Session, storage: Storage, document: Document, password_id: uuid.UUID
) -> None:
    """Try the user's saved password `password_id` on `document` and, when it opens it, run the
    pipeline again. A saved password that doesn't open it costs none of the five tries. The
    password is decrypted in memory only, and never returned, logged or repeated.
    Raises `NotNeeded`, `TooManyTries`, `SavedNotFound`, `Invalid` or `SavedDidntOpen`."""
    db.refresh(document, with_for_update=True)
    if document.status != DocumentStatus.PASSWORD_NEEDED or document.original_key is None:
        raise NotNeeded(NOT_NEEDED)
    if document.password_attempts >= MAX_ATTEMPTS:
        raise TooManyTries(TOO_MANY_TRIES)
    row = get_password(db, document.user_id, password_id)
    if row is None:
        raise SavedNotFound(SAVED_NOT_FOUND)
    if row.encrypted_password is None:
        raise Invalid(SAVED_ASKS)

    with storage.open(document.original_key) as handle:
        data = handle.read()
    try:
        password = decrypt(row.encrypted_password)
    except DecryptionError:  # made with another APP_ENCRYPTION_KEY; the user saves it again
        log.warning("password prompt: saved password %s can't be decrypted", row.id)
        raise SavedDidntOpen(SAVED_DIDNT_OPEN) from None
    opened = _opens(data, password)
    del password
    if not opened:
        log.info(
            "password prompt: document %s: saved password %s didn't open it", document.id, row.id
        )
        raise SavedDidntOpen(SAVED_DIDNT_OPEN)

    # Preprocess tries every saved password (`app.passwords.unlock`), so this one opens it there.
    row.last_used_at = func.now()
    document.password_attempts = 0
    document.rejection_reason = None
    transition(db, document, DocumentStatus.QUEUED, {"action": "saved_password_picked"})
    db.commit()
    log.info("password prompt: document %s opened with saved password %s", document.id, row.id)
    start_pipeline(document.user_id, document.id)

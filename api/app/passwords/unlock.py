"""Opening a password-protected PDF with the user's saved passwords (S-24.2, architecture §9.2).

1. Work out the bank: for a file from Gmail, from the email's sender first (`bank_from_sender`,
   S-32.2); then from the file name (`bank_from_filename`).
2. Try the user's saved passwords: that bank's first (its accounts', then the bank's own), then
   the user's others, most recently used first. Rows set to "ask every time" have none to try.
3. Each password is decrypted in memory, handed to the open PDF and dropped. The file on disk stays
   encrypted, and no password is logged, stored in plain text or sent anywhere.

Before those, a password the user typed for this document without saving it (S-24.3,
`app.passwords.one_time`) is tried, once. When none works, the caller leaves the document at
`password_needed` and the user is asked (`app.passwords.prompt`).
"""

import datetime as dt
import logging
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import pymupdf
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.crypto import DecryptionError, decrypt
from app.models import Account, Document, DocumentPassword
from app.passwords import one_time
from app.passwords.banks import bank_from_filename, bank_from_sender, same_bank
from app.passwords.service import list_passwords

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Candidate:
    row_id: uuid.UUID
    token: str  # still encrypted


def user_banks(db: Session, user_id: uuid.UUID) -> list[str]:
    """The banks of the user's accounts and saved passwords."""
    accounts = db.scalars(select(Account.bank).where(Account.user_id == user_id)).all()
    saved = [bank for _, bank in list_passwords(db, user_id)]
    return list(dict.fromkeys(b for b in [*accounts, *saved] if b))


def bank_for(db: Session, document: Document) -> str | None:
    """The user's bank that `document` is from, as far as can be told; None when unknown. A file
    from Gmail is from its sender's bank when the sender names one of the user's banks."""
    banks = user_banks(db, document.user_id)
    source = document.source_email or {}
    by_sender = bank_from_sender(source.get("from_email"), source.get("from_name"), banks)
    if by_sender is not None:
        return by_sender
    return bank_from_filename(document.original_filename, banks)


def candidates(db: Session, document: Document) -> list[Candidate]:
    """The saved passwords to try on `document`, in order, still encrypted."""
    bank = bank_for(db, document)
    rows = [
        (row, row_bank)
        for row, row_bank in list_passwords(db, document.user_id)
        if row.encrypted_password is not None
    ]
    epoch = dt.datetime.min.replace(tzinfo=dt.UTC)

    def order(item: tuple[DocumentPassword, str]) -> tuple[bool, bool, float]:
        row, row_bank = item
        matches = bank is not None and same_bank(row_bank, bank)
        used = (row.last_used_at or epoch).timestamp()
        return (not matches, row.account_id is None, -used)

    return [
        Candidate(row.id, row.encrypted_password)
        for row, _ in sorted(rows, key=order)
        if row.encrypted_password is not None
    ]


def _passwords(found: list[Candidate]) -> Iterator[tuple[uuid.UUID, str]]:
    for candidate in found:
        try:
            yield candidate.row_id, decrypt(candidate.token)
        except DecryptionError:  # made with another APP_ENCRYPTION_KEY; the user saves it again
            log.warning("unlock: saved password %s can't be decrypted", candidate.row_id)


def unlock(db: Session, document: Document, pdf: pymupdf.Document) -> bool:
    """Open `pdf` (the document's file, already read into memory) with the password the user gave
    for it, or one of their saved passwords. On success True is returned and the PDF can be read;
    a saved row that opened it gets `last_used_at` set (the caller commits).
    `db` must be scoped to the document's user."""
    given = one_time.take(document.user_id, document.id)
    if given is not None:
        opened = pdf.authenticate(given) > 0
        del given
        if opened:
            log.info("unlock: document %s opened with the password the user gave", document.id)
            return True
    found = candidates(db, document)
    for row_id, password in _passwords(found):
        opened = pdf.authenticate(password) > 0
        del password
        if opened:
            db.query(DocumentPassword).filter(DocumentPassword.id == row_id).update(
                {DocumentPassword.last_used_at: func.now()}, synchronize_session=False
            )
            log.info("unlock: document %s opened with saved password %s", document.id, row_id)
            return True
    log.info("unlock: document %s: none of %d saved passwords opened it", document.id, len(found))
    return False

"""Saved statement passwords: save, replace, delete, list (S-24.2, architecture §9.2, §15).

Write-only: a password goes in encrypted (`app.crypto`) and only ever comes out, decrypted in
memory, to open a PDF (`app.passwords.unlock`). Nothing here returns, logs or repeats it, and every
error message is safe to show.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.crypto import encrypt
from app.models import Account, DocumentPassword

MAX_PASSWORDS = 100
MAX_PASSWORD_LENGTH = 128  # PDF passwords are at most 127 bytes

PASSWORD_REQUIRED = 'Enter the password, or choose "Ask every time".'  # noqa: S105 - a message
NO_PASSWORD_WHEN_ASKING = 'Leave the password empty when you choose "Ask every time".'  # noqa: S105 - a message
HINT_HAS_PASSWORD = "The hint can't contain the password."  # noqa: S105 - a message
ACCOUNT_OR_BANK = "Choose an account or enter a bank."
UNKNOWN_ACCOUNT = "Account not found."
DUPLICATE_ACCOUNT = "This account already has a password. Replace it instead."
DUPLICATE_BANK = "This bank already has a password. Replace it instead."
TOO_MANY = f"You can save at most {MAX_PASSWORDS} passwords."


class PasswordError(Exception):
    """A request the user can fix; the message never contains the password."""


@dataclass(frozen=True)
class Secret:
    """What the user typed. `password` is None when they want to be asked every time."""

    password: str | None
    hint: str | None
    ask_every_time: bool

    def __repr__(self) -> str:  # never shows the password, even in a traceback
        return f"Secret(hint={self.hint!r}, ask_every_time={self.ask_every_time})"


def checked_secret(secret: Secret) -> Secret:
    """`secret` tidied up (hint spacing), or `PasswordError` when it can't be saved."""
    password = secret.password or None
    hint = " ".join((secret.hint or "").split()) or None
    if secret.ask_every_time:
        if password is not None:
            raise PasswordError(NO_PASSWORD_WHEN_ASKING)
    elif password is None:
        raise PasswordError(PASSWORD_REQUIRED)
    if password is not None and hint is not None and password.lower() in hint.lower():
        raise PasswordError(HINT_HAS_PASSWORD)
    return Secret(password=password, hint=hint, ask_every_time=secret.ask_every_time)


def _apply(row: DocumentPassword, secret: Secret) -> None:
    row.encrypted_password = encrypt(secret.password) if secret.password is not None else None
    row.hint = secret.hint
    row.ask_every_time = secret.ask_every_time


def list_passwords(db: Session, user_id: uuid.UUID) -> list[tuple[DocumentPassword, str]]:
    """Every saved password row with its bank (the account's bank for an account's row), by bank.
    Callers must never return `encrypted_password`."""
    rows = db.execute(
        select(DocumentPassword, Account.bank)
        .outerjoin(Account, Account.id == DocumentPassword.account_id)
        .where(DocumentPassword.user_id == user_id)
    ).all()
    named = [(row, row.bank or account_bank or "") for row, account_bank in rows]
    return sorted(named, key=lambda r: (r[1].lower(), r[0].account_id is not None, str(r[0].id)))


def get_password(
    db: Session, user_id: uuid.UUID, password_id: uuid.UUID
) -> DocumentPassword | None:
    return db.scalar(
        select(DocumentPassword).where(
            DocumentPassword.id == password_id, DocumentPassword.user_id == user_id
        )
    )


def _commit(db: Session, row: DocumentPassword) -> DocumentPassword:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        message = str(exc.orig)
        if "uq_document_passwords_user_account" in message:
            raise PasswordError(DUPLICATE_ACCOUNT) from None
        if "uq_document_passwords_user_bank" in message:
            raise PasswordError(DUPLICATE_BANK) from None
        raise PasswordError("Couldn't save the password.") from None  # never re-raise its values
    db.refresh(row)
    return row


def create_password(
    db: Session,
    user_id: uuid.UUID,
    secret: Secret,
    *,
    account_id: uuid.UUID | None = None,
    bank: str | None = None,
) -> DocumentPassword:
    """Save a password for one of the user's accounts, or for a bank, and commit."""
    bank = " ".join((bank or "").split()) or None
    if (account_id is None) == (bank is None):
        raise PasswordError(ACCOUNT_OR_BANK)
    secret = checked_secret(secret)
    if (
        account_id is not None
        and db.scalar(
            select(Account.id).where(Account.id == account_id, Account.user_id == user_id)
        )
        is None
    ):
        raise PasswordError(UNKNOWN_ACCOUNT)
    if len(list_passwords(db, user_id)) >= MAX_PASSWORDS:
        raise PasswordError(TOO_MANY)
    row = DocumentPassword(user_id=user_id, account_id=account_id, bank=bank)
    _apply(row, secret)
    db.add(row)
    return _commit(db, row)


def replace_password(db: Session, row: DocumentPassword, secret: Secret) -> DocumentPassword:
    """Replace the password, hint and "ask every time" of a saved row, and commit."""
    _apply(row, checked_secret(secret))
    return _commit(db, row)


def delete_password(db: Session, row: DocumentPassword) -> None:
    db.delete(row)
    db.commit()

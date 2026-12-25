"""Saved statement passwords (S-24.2, architecture §9.2, §15).

    GET    /passwords          what is saved: account or bank, hint, "ask every time", last used
    POST   /passwords          save one for an account or a bank
    PUT    /passwords/{id}     replace one

Saving or replacing a password queues the user's "password needed" documents again, so they try
it (S-34.5, `app.passwords.requeue`).
    DELETE /passwords/{id}     delete one

Write-only: no answer ever carries a password, encrypted or not. Saving answers only "saved" and
the hint. The user's own data only: none of these answers while an admin views as a user (§13).
"""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from fastapi import status as http
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.deps import CurrentUser, UserDB
from app.models import DocumentPassword
from app.passwords.requeue import requeue_password_needed
from app.passwords.service import (
    MAX_PASSWORD_LENGTH,
    PasswordError,
    Secret,
    create_password,
    delete_password,
    get_password,
    list_passwords,
    replace_password,
)

router = APIRouter(tags=["passwords"], responses={401: {}})

NOT_FOUND = "Password not found."


class PasswordOut(BaseModel):
    """A saved password, without the password."""

    id: uuid.UUID
    account_id: uuid.UUID | None
    bank: str
    hint: str | None
    ask_every_time: bool
    last_used_at: datetime | None
    updated_at: datetime

    @classmethod
    def of(cls, row: DocumentPassword, bank: str) -> "PasswordOut":
        return cls(
            id=row.id,
            account_id=row.account_id,
            bank=bank,
            hint=row.hint,
            ask_every_time=row.ask_every_time,
            last_used_at=row.last_used_at,
            updated_at=row.updated_at,
        )


class Saved(BaseModel):
    status: Literal["saved"] = "saved"
    hint: str | None


class SecretIn(BaseModel):
    password: str | None = Field(default=None, max_length=MAX_PASSWORD_LENGTH)
    hint: str | None = Field(default=None, max_length=100)
    ask_every_time: bool = False

    def secret(self) -> Secret:
        return Secret(password=self.password, hint=self.hint, ask_every_time=self.ask_every_time)

    def __repr__(self) -> str:  # never shows the password
        return f"SecretIn(hint={self.hint!r}, ask_every_time={self.ask_every_time})"

    __str__ = __repr__


class PasswordIn(SecretIn):
    account_id: uuid.UUID | None = None
    bank: str | None = Field(default=None, max_length=100)


def _open_waiting(db: Session, user_id: uuid.UUID, row: DocumentPassword) -> None:
    """A password was saved: the user's "password needed" documents try it (S-34.5)."""
    if row.encrypted_password is not None:
        requeue_password_needed(db, user_id)


@router.get("/passwords", response_model=list[PasswordOut])
def get_passwords(user: CurrentUser, db: UserDB) -> list[PasswordOut]:
    return [PasswordOut.of(row, bank) for row, bank in list_passwords(db, user.id)]


@router.post(
    "/passwords", response_model=Saved, status_code=http.HTTP_201_CREATED, responses={400: {}}
)
def save_password(body: PasswordIn, user: CurrentUser, db: UserDB) -> Saved:
    try:
        row = create_password(
            db, user.id, body.secret(), account_id=body.account_id, bank=body.bank
        )
    except PasswordError as exc:
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    _open_waiting(db, user.id, row)
    return Saved(hint=row.hint)


@router.put("/passwords/{password_id}", response_model=Saved, responses={400: {}, 404: {}})
def change_password(password_id: uuid.UUID, body: SecretIn, user: CurrentUser, db: UserDB) -> Saved:
    row = get_password(db, user.id, password_id)
    if row is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    try:
        row = replace_password(db, row, body.secret())
    except PasswordError as exc:
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    _open_waiting(db, user.id, row)
    return Saved(hint=row.hint)


@router.delete(
    "/passwords/{password_id}", status_code=http.HTTP_204_NO_CONTENT, responses={404: {}}
)
def remove_password(password_id: uuid.UUID, user: CurrentUser, db: UserDB) -> Response:
    row = get_password(db, user.id, password_id)
    if row is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    delete_password(db, row)
    return Response(status_code=http.HTTP_204_NO_CONTENT)

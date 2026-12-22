"""Payees (S-27.3, architecture §10.1): Settings → Payees.

    GET    /payees        the signed-in user's payees, by name
    POST   /payees        add one
    PUT    /payees/{id}   edit one
    DELETE /payees/{id}   delete one: their transfers count again

The user's own data only: none of these answers while an admin views as a user (§13). Each change
works out the spend status of the user's money sent to others again.
"""

import uuid

from fastapi import APIRouter, HTTPException, Response
from fastapi import status as http
from pydantic import BaseModel, ConfigDict, Field

from app.auth.deps import CurrentUser, UserDB
from app.models import Payee, PayeeKind
from app.statements.payees import (
    NAME_MAX,
    PATTERN_MAX,
    PayeeError,
    PayeeFields,
    create_payee,
    delete_payee,
    list_payees,
    update_payee,
)

router = APIRouter(prefix="/payees", tags=["payees"], responses={401: {}})

NOT_FOUND = "Payee not found."


class PayeeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    pattern: str
    kind: PayeeKind
    counts_as_spend: bool


class PayeeIn(BaseModel):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    # What finds their transactions: words of a name, or a UPI VPA. Empty: the name.
    pattern: str | None = Field(default=None, max_length=PATTERN_MAX)
    kind: PayeeKind
    # Empty: yes, except for the user's own accounts.
    counts_as_spend: bool | None = None

    def fields(self) -> PayeeFields:
        return PayeeFields(
            name=self.name,
            pattern=self.pattern,
            kind=self.kind,
            counts_as_spend=self.counts_as_spend,
        )


def _found(db: UserDB, user_id: uuid.UUID, payee_id: uuid.UUID) -> Payee:
    payee = db.get(Payee, payee_id)
    if payee is None or payee.user_id != user_id:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    return payee


@router.get("", response_model=list[PayeeOut])
def get_payees(user: CurrentUser, db: UserDB) -> list[PayeeOut]:
    return [PayeeOut.model_validate(p) for p in list_payees(db, user.id)]


@router.post("", response_model=PayeeOut, status_code=http.HTTP_201_CREATED, responses={400: {}})
def add_payee(body: PayeeIn, user: CurrentUser, db: UserDB) -> PayeeOut:
    try:
        payee = create_payee(db, user.id, body.fields())
    except PayeeError as exc:
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    return PayeeOut.model_validate(payee)


@router.put("/{payee_id}", response_model=PayeeOut, responses={400: {}, 404: {}})
def edit_payee(payee_id: uuid.UUID, body: PayeeIn, user: CurrentUser, db: UserDB) -> PayeeOut:
    payee = _found(db, user.id, payee_id)
    try:
        payee = update_payee(db, payee, body.fields())
    except PayeeError as exc:
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    return PayeeOut.model_validate(payee)


@router.delete(
    "/{payee_id}",
    status_code=http.HTTP_204_NO_CONTENT,
    responses={404: {}},
    response_class=Response,
)
def remove_payee(payee_id: uuid.UUID, user: CurrentUser, db: UserDB) -> Response:
    delete_payee(db, _found(db, user.id, payee_id))
    return Response(status_code=http.HTTP_204_NO_CONTENT)

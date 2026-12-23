"""The payment links API (S-28.2, architecture §10.4).

    GET    /invoices/{id}/payments        the transactions paying an invoice, and suggestions
    GET    /transactions/{id}/payments    the invoices a transaction pays, and suggestions
    GET    /payment-links/candidates      the "Link manually" search: ?invoice_id= or ?txn_id=,
                                          and an optional ?q=
    POST   /payment-links                 link an invoice and a transaction, or accept a
                                          suggestion of them; the amount is optional
    PATCH  /payment-links/{id}            change the amount a link allocates
    DELETE /payment-links/{id}            reject a suggestion or unlink a link (kept as rejected,
                                          so it is never suggested again)

The signed-in user's own rows only, in their row-level-security scope. None of these answers
during an admin's "view as": transactions are never shown to the admin (§13).
"""

import uuid
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from fastapi import status as http
from pydantic import BaseModel, Field

from app.auth.deps import CurrentUser, UserDB
from app.matching import manual, views
from app.matching.views import (
    InvoiceCandidate,
    InvoicePayments,
    LinkOut,
    TxnCandidate,
    TxnPayments,
)

router = APIRouter(tags=["payments"], responses={401: {}})

ONE_SIDE = "Give an invoice or a transaction, not both."

Amount = Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=2)]


class LinkIn(BaseModel):
    invoice_id: uuid.UUID
    txn_id: uuid.UUID
    allocated_amount: Amount | None = None


class AmountIn(BaseModel):
    allocated_amount: Amount


class Candidates(BaseModel):
    invoices: list[InvoiceCandidate] = []
    transactions: list[TxnCandidate] = []


def _not_found(exc: manual.NotFound) -> HTTPException:
    return HTTPException(http.HTTP_404_NOT_FOUND, str(exc))


def _refused(exc: manual.LinkError) -> HTTPException:
    return HTTPException(http.HTTP_409_CONFLICT, str(exc))


def _one(db: UserDB, user: CurrentUser, link_id: uuid.UUID) -> LinkOut:
    (out,) = views.links_by_id(db, user.id, [link_id])
    return out


@router.get("/invoices/{invoice_id}/payments", response_model=InvoicePayments, responses={404: {}})
def invoice_payments(invoice_id: uuid.UUID, user: CurrentUser, db: UserDB) -> InvoicePayments:
    try:
        return views.invoice_payments(db, user.id, invoice_id)
    except manual.NotFound as exc:
        raise _not_found(exc) from None


@router.get("/transactions/{txn_id}/payments", response_model=TxnPayments, responses={404: {}})
def txn_payments(txn_id: uuid.UUID, user: CurrentUser, db: UserDB) -> TxnPayments:
    try:
        return views.txn_payments(db, user.id, txn_id)
    except manual.NotFound as exc:
        raise _not_found(exc) from None


@router.get("/payment-links/candidates", response_model=Candidates, responses={400: {}, 404: {}})
def candidates(
    user: CurrentUser,
    db: UserDB,
    invoice_id: uuid.UUID | None = None,
    txn_id: uuid.UUID | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
) -> Candidates:
    if (invoice_id is None) == (txn_id is None):
        raise HTTPException(http.HTTP_400_BAD_REQUEST, ONE_SIDE)
    text = (q or "").strip() or None
    try:
        if invoice_id is not None:
            return Candidates(transactions=views.txn_candidates(db, user.id, invoice_id, text))
        if txn_id is None:  # ruled out above; this tells the type checker
            raise HTTPException(http.HTTP_400_BAD_REQUEST, ONE_SIDE)
        return Candidates(invoices=views.invoice_candidates(db, user.id, txn_id, text))
    except manual.NotFound as exc:
        raise _not_found(exc) from None


@router.post(
    "/payment-links",
    response_model=LinkOut,
    status_code=http.HTTP_201_CREATED,
    responses={404: {}, 409: {}},
)
def create_link(body: LinkIn, user: CurrentUser, db: UserDB) -> LinkOut:
    try:
        found = manual.link(db, user.id, body.invoice_id, body.txn_id, body.allocated_amount)
    except manual.NotFound as exc:
        db.rollback()
        raise _not_found(exc) from None
    except manual.LinkError as exc:
        db.rollback()
        raise _refused(exc) from None
    db.commit()
    return _one(db, user, found.id)


@router.patch("/payment-links/{link_id}", response_model=LinkOut, responses={404: {}, 409: {}})
def change_amount(link_id: uuid.UUID, body: AmountIn, user: CurrentUser, db: UserDB) -> LinkOut:
    try:
        manual.set_amount(db, user.id, link_id, body.allocated_amount)
    except manual.NotFound as exc:
        db.rollback()
        raise _not_found(exc) from None
    except manual.LinkError as exc:
        db.rollback()
        raise _refused(exc) from None
    db.commit()
    return _one(db, user, link_id)


@router.delete(
    "/payment-links/{link_id}", status_code=http.HTTP_204_NO_CONTENT, responses={404: {}}
)
def remove_link(link_id: uuid.UUID, user: CurrentUser, db: UserDB) -> None:
    try:
        manual.unlink(db, user.id, link_id)
    except manual.NotFound as exc:
        db.rollback()
        raise _not_found(exc) from None
    db.commit()

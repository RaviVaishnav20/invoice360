"""Upload tokens for the iOS Shortcut (S-16.4, architecture §7).

    GET    /upload-tokens             the signed-in user's tokens (never the tokens themselves)
    POST   /upload-tokens             make one; the token is in this answer only
    DELETE /upload-tokens/{id}        revoke one: it stops working at once
    POST   /upload-token/documents    upload with `Authorization: Bearer <token>`, no session

The first three use the session and its scoped database session, like every other user endpoint.
The last finds the token's owner with `upload_token_owner` (migration 0028) and scopes the request's
database session to them, so row-level security applies exactly as for a signed-in upload.
"""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, File, Header, HTTPException, Response, UploadFile
from fastapi import status as http
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from app.auth.deps import CurrentUser, UserDB
from app.db import get_db
from app.documents.router import StorageDep, UploadOut
from app.documents.service import MAX_FILES, IncomingFile, UploadError, upload_documents
from app.models import SourceChannel, User
from app.ratelimit import limit_token_upload, limit_tokens
from app.upload_tokens.service import (
    MAX_LABEL,
    TokenLimit,
    authenticate,
    create_token,
    list_tokens,
    revoke_token,
)

router = APIRouter(tags=["upload tokens"], responses={401: {}})

NOT_FOUND = "Token not found."
TOKEN_NOT_VALID = "This upload token isn't valid. Make a new one in Settings."  # noqa: S105


class TokenOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    label: str
    created_at: datetime
    last_used_at: datetime | None


class NewTokenOut(TokenOut):
    token: str


class TokenIn(BaseModel):
    label: str = Field(min_length=1, max_length=MAX_LABEL)

    @field_validator("label")
    @classmethod
    def _strip(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Enter a name.")
        return value


@router.get("/upload-tokens", response_model=list[TokenOut])
def get_tokens(user: CurrentUser, db: UserDB) -> list[TokenOut]:
    return [TokenOut.model_validate(t) for t in list_tokens(db, user.id)]


@router.post(
    "/upload-tokens",
    response_model=NewTokenOut,
    status_code=http.HTTP_201_CREATED,
    responses={409: {}, 429: {}},
    dependencies=[Depends(limit_tokens)],
)
def make_token(body: TokenIn, user: CurrentUser, db: UserDB) -> NewTokenOut:
    """Make a token. Its value is in this answer only: copy it into the Shortcut now."""
    try:
        new = create_token(db, user.id, body.label)
    except TokenLimit as exc:
        raise HTTPException(http.HTTP_409_CONFLICT, str(exc)) from None
    saved = TokenOut.model_validate(new.row).model_dump()
    return NewTokenOut.model_validate({**saved, "token": new.token})


@router.delete(
    "/upload-tokens/{token_id}", status_code=http.HTTP_204_NO_CONTENT, responses={404: {}}
)
def delete_token(token_id: uuid.UUID, user: CurrentUser, db: UserDB) -> None:
    if not revoke_token(db, user.id, token_id):
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)


def get_token_user(
    db: Annotated[Session, Depends(get_db)],
    authorization: Annotated[str | None, Header()] = None,
) -> User:
    """The owner of the bearer token; 401 otherwise. Scopes the request's session to them."""
    scheme, _, token = (authorization or "").partition(" ")
    user = authenticate(db, token.strip()) if scheme.lower() == "bearer" else None
    if user is None:
        raise HTTPException(
            http.HTTP_401_UNAUTHORIZED, TOKEN_NOT_VALID, headers={"WWW-Authenticate": "Bearer"}
        )
    return user


TokenUser = Annotated[User, Depends(get_token_user)]


@router.post(
    "/upload-token/documents",
    response_model=UploadOut,
    status_code=http.HTTP_201_CREATED,
    responses={422: {"model": UploadOut}, 429: {}},
    dependencies=[Depends(limit_token_upload)],
)
def upload_with_token(
    user: TokenUser,
    db: Annotated[Session, Depends(get_db)],
    storage: StorageDep,
    response: Response,
    files: Annotated[list[UploadFile], File(description=f"Up to {MAX_FILES} files")],
) -> UploadOut:
    """Store each file as a document in a new batch, as from the Upload tab. 422 when none was
    stored."""
    incoming = [IncomingFile(f.filename or "", f.file) for f in files]
    try:
        result = upload_documents(db, storage, user.id, incoming, channel=SourceChannel.SHORTCUT)
    except UploadError as exc:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    if not result.stored_any:
        response.status_code = http.HTTP_422_UNPROCESSABLE_CONTENT
    return UploadOut.model_validate(result, from_attributes=True)

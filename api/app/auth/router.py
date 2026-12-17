"""POST /auth/login, POST /auth/logout, GET and PATCH /auth/me, POST /auth/password."""

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.deps import CurrentUser, get_lockout, get_session_store
from app.auth.lockout import LoginLockout
from app.auth.passwords import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    burn_verify_time,
    hash_password,
    needs_rehash,
    verify_password,
)
from app.auth.sessions import SessionStore
from app.config import get_settings
from app.db import get_db
from app.models import User, UserStatus
from app.profile import DisplayCurrency, HomeCountry

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

BAD_CREDENTIALS = "Incorrect email or password."
LOCKED = "Too many failed attempts. Try again in 15 minutes."
DISABLED = "This account is disabled. Ask your admin."
WRONG_CURRENT_PASSWORD = "Your current password is incorrect."  # noqa: S105 - a message
SAME_PASSWORD = "Choose a password different from the current one."  # noqa: S105 - a message


def normalize_email(email: str) -> str:
    return email.strip().lower()


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=1024)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    display_name: str
    role: str
    display_currency: str
    home_country: str | None
    must_change_password: bool


class ProfileUpdate(BaseModel):
    """Fields left out are unchanged; `home_country: null` clears it."""

    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    display_currency: DisplayCurrency | None = None
    home_country: HomeCountry | None = None


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)
    new_password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


@router.post(
    "/login",
    response_model=UserOut,
    responses={401: {}, 403: {}, 429: {}},
)
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    sessions: Annotated[SessionStore, Depends(get_session_store)],
    lockout: Annotated[LoginLockout, Depends(get_lockout)],
) -> User:
    settings = get_settings()
    email = normalize_email(body.email)

    if lockout.is_locked(email):
        logger.info("Login refused: account locked")
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, LOCKED)

    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        burn_verify_time(body.password)
        password_ok = False
    else:
        password_ok = verify_password(user.password_hash, body.password)

    if user is None or not password_ok:
        lockout.record_failure(email)
        logger.info("Login failed")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, BAD_CREDENTIALS)

    # Only someone who knows the password learns that the account is disabled.
    if user.status != UserStatus.ACTIVE:
        raise HTTPException(status.HTTP_403_FORBIDDEN, DISABLED)

    lockout.clear(email)
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
        db.commit()

    # Never reuse a session token that existed before sign-in.
    old_token = request.cookies.get(settings.session_cookie_name)
    if old_token:
        sessions.delete(old_token)

    response.set_cookie(
        settings.session_cookie_name,
        sessions.create(user.id),
        max_age=settings.session_ttl_seconds,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
    return user


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    request: Request,
    response: Response,
    sessions: Annotated[SessionStore, Depends(get_session_store)],
) -> None:
    settings = get_settings()
    token = request.cookies.get(settings.session_cookie_name)
    if token:
        sessions.delete(token)
    response.delete_cookie(
        settings.session_cookie_name,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )


@router.get("/me", response_model=UserOut, responses={401: {}})
def me(user: CurrentUser) -> User:
    return user


@router.patch("/me", response_model=UserOut, responses={401: {}, 422: {}})
def update_me(
    body: ProfileUpdate, user: CurrentUser, db: Annotated[Session, Depends(get_db)]
) -> User:
    if body.display_name is not None:
        name = body.display_name.strip()
        if not name:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Enter a name.")
        user.display_name = name
    if body.display_currency is not None:
        user.display_currency = body.display_currency
    if "home_country" in body.model_fields_set:
        user.home_country = body.home_country
    db.commit()
    return user


@router.post("/password", response_model=UserOut, responses={400: {}, 401: {}, 429: {}})
def change_password(
    body: PasswordChange,
    request: Request,
    user: CurrentUser,
    db: Annotated[Session, Depends(get_db)],
    sessions: Annotated[SessionStore, Depends(get_session_store)],
    lockout: Annotated[LoginLockout, Depends(get_lockout)],
) -> User:
    """Change your own password. Ends your other sessions and keeps this one. Wrong current
    passwords count towards the same lockout as sign-in, so a stolen session can't guess it."""
    if lockout.is_locked(user.email):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, LOCKED)
    if not verify_password(user.password_hash, body.current_password):
        lockout.record_failure(user.email)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, WRONG_CURRENT_PASSWORD)
    if body.new_password == body.current_password:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, SAME_PASSWORD)
    lockout.clear(user.email)
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    db.commit()
    sessions.revoke_all(user.id, keep_token=request.cookies.get(get_settings().session_cookie_name))
    return user

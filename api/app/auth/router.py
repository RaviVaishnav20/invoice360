"""POST /auth/login, POST /auth/logout, GET and PATCH /auth/me, POST /auth/password."""

import logging
import uuid
from typing import Annotated

import redis
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.admin.view_as import ViewAsStore, finish, view_as_allowed
from app.auth.deps import (
    CurrentUser,
    current_view_as,
    get_lockout,
    get_session_store,
    get_view_as_store,
)
from app.auth.e2e import is_e2e_account
from app.auth.lockout import SIGNED_IN, LoginLockout
from app.auth.passwords import (
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    burn_verify_time,
    hash_password,
    needs_rehash,
    verify_password,
)
from app.auth.sessions import SessionStore
from app.auth.temporary import temporary_password_allowed
from app.config import get_settings
from app.db import get_db
from app.models import User, UserStatus
from app.profile import DisplayCurrency, HomeCountry
from app.ratelimit import client_ip, limit_sign_in, record_sign_in_failure
from app.redis_client import get_redis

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


class ViewedUser(BaseModel):
    id: uuid.UUID
    display_name: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    display_name: str
    role: str
    display_currency: str
    home_country: str | None
    must_change_password: bool
    notify_warranty_expiry: bool
    notify_return_window: bool
    notify_contract_end: bool  # S-21.4
    notify_missing_invoice: bool  # S-28.3
    notify_card_due: bool  # S-29.2
    # The user an admin is viewing as, read-only (S-15.2); only `GET /auth/me` fills it.
    view_as: ViewedUser | None = None


class ProfileUpdate(BaseModel):
    """Fields left out are unchanged; `home_country: null` clears it."""

    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    display_currency: DisplayCurrency | None = None
    home_country: HomeCountry | None = None
    notify_warranty_expiry: bool | None = None
    notify_return_window: bool | None = None
    notify_contract_end: bool | None = None
    notify_missing_invoice: bool | None = None
    notify_card_due: bool | None = None


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)
    new_password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


@router.post(
    "/login",
    response_model=UserOut,
    responses={401: {}, 403: {}, 429: {}},
    dependencies=[Depends(limit_sign_in)],
)
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    sessions: Annotated[SessionStore, Depends(get_session_store)],
    lockout: Annotated[LoginLockout, Depends(get_lockout)],
    view_as: Annotated[ViewAsStore, Depends(get_view_as_store)],
    client: Annotated[redis.Redis, Depends(get_redis)],
) -> User:
    settings = get_settings()
    email = normalize_email(body.email)
    address = client_ip(request)

    if lockout.is_locked(email, address):
        logger.info("Login refused: account locked")
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, LOCKED)

    # The end-to-end test accounts sign in only in the e2e stack (REVIEW H1).
    test_account = is_e2e_account(email) and not settings.e2e_stack
    user = None if test_account else db.scalar(select(User).where(User.email == email))
    if user is None:
        burn_verify_time(body.password)
        password_ok = False
    else:
        password_ok = verify_password(user.password_hash, body.password)

    if user is None or not password_ok:
        lockout.record_failure(email, address)
        record_sign_in_failure(client, request)
        logger.info("Login failed")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, BAD_CREDENTIALS)

    # Only someone who knows the password learns that the account is disabled.
    if user.status != UserStatus.ACTIVE:
        raise HTTPException(status.HTTP_403_FORBIDDEN, DISABLED)

    lockout.clear(email, address)
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)
        db.commit()

    # Never reuse a session token that existed before sign-in.
    old_token = request.cookies.get(settings.session_cookie_name)
    if old_token:
        old_user_id = sessions.peek(old_token)
        finish(db, view_as, old_token, db.get(User, old_user_id) if old_user_id else None)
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
    db: Annotated[Session, Depends(get_db)],
    sessions: Annotated[SessionStore, Depends(get_session_store)],
    view_as: Annotated[ViewAsStore, Depends(get_view_as_store)],
) -> None:
    settings = get_settings()
    token = request.cookies.get(settings.session_cookie_name)
    if token:
        user_id = sessions.peek(token)
        finish(db, view_as, token, db.get(User, user_id) if user_id else None)
        sessions.delete(token)
    response.delete_cookie(
        settings.session_cookie_name,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )


@router.get("/me", response_model=UserOut, responses={401: {}})
@view_as_allowed
@temporary_password_allowed
def me(request: Request, user: CurrentUser, db: Annotated[Session, Depends(get_db)]) -> UserOut:
    out = UserOut.model_validate(user)
    state = current_view_as(request)
    viewed = db.get(User, state.user_id) if state else None
    if viewed is not None:
        out.view_as = ViewedUser(id=viewed.id, display_name=viewed.display_name)
    return out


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
    if body.notify_warranty_expiry is not None:
        user.notify_warranty_expiry = body.notify_warranty_expiry
    if body.notify_return_window is not None:
        user.notify_return_window = body.notify_return_window
    if body.notify_contract_end is not None:
        user.notify_contract_end = body.notify_contract_end
    if body.notify_missing_invoice is not None:
        user.notify_missing_invoice = body.notify_missing_invoice
    if body.notify_card_due is not None:
        user.notify_card_due = body.notify_card_due
    db.commit()
    return user


@router.post("/password", response_model=UserOut, responses={400: {}, 401: {}, 429: {}})
@temporary_password_allowed
def change_password(
    body: PasswordChange,
    request: Request,
    user: CurrentUser,
    db: Annotated[Session, Depends(get_db)],
    sessions: Annotated[SessionStore, Depends(get_session_store)],
    lockout: Annotated[LoginLockout, Depends(get_lockout)],
) -> User:
    """Change your own password. Ends your other sessions and keeps this one. Wrong current
    passwords lock it as sign-in locks, whatever the address, so a stolen session can't guess
    it."""
    if lockout.is_locked(user.email, SIGNED_IN):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, LOCKED)
    if not verify_password(user.password_hash, body.current_password):
        lockout.record_failure(user.email, SIGNED_IN)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, WRONG_CURRENT_PASSWORD)
    if body.new_password == body.current_password:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, SAME_PASSWORD)
    lockout.clear(user.email, SIGNED_IN)
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    db.commit()
    sessions.revoke_all(user.id, keep_token=request.cookies.get(get_settings().session_cookie_name))
    return user

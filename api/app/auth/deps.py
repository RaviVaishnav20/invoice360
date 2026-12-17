"""FastAPI dependencies for sign-in."""

from typing import Annotated

import redis
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth.lockout import LoginLockout
from app.auth.sessions import SessionStore
from app.config import get_settings
from app.db import get_db, scope_to_user
from app.models import User, UserRole, UserStatus
from app.redis_client import get_redis

NOT_SIGNED_IN = "Not signed in."
ADMINS_ONLY = "Only admins can do this."


def get_session_store(client: Annotated[redis.Redis, Depends(get_redis)]) -> SessionStore:
    return SessionStore(client, get_settings().session_ttl_seconds)


def get_lockout(client: Annotated[redis.Redis, Depends(get_redis)]) -> LoginLockout:
    settings = get_settings()
    return LoginLockout(client, settings.login_max_failures, settings.login_lockout_seconds)


def get_current_user(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    sessions: Annotated[SessionStore, Depends(get_session_store)],
) -> User:
    """The signed-in, active user; 401 otherwise. A disabled user's session is ended.

    Scopes the request's database session to this user (`SET LOCAL app.user_id` in each
    transaction), so row-level security shows only their rows for the rest of the request."""
    token = request.cookies.get(get_settings().session_cookie_name)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, NOT_SIGNED_IN)
    user_id = sessions.get(token)
    user = db.get(User, user_id) if user_id else None
    if user is None or user.status != UserStatus.ACTIVE:
        sessions.delete(token)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, NOT_SIGNED_IN)
    scope_to_user(db, user.id)
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def get_user_db(user: CurrentUser, db: Annotated[Session, Depends(get_db)]) -> Session:
    """The request's database session, scoped to the signed-in user (401 when signed out). Use it
    for every endpoint that reads or writes a user's own data."""
    return db


UserDB = Annotated[Session, Depends(get_user_db)]


def require_admin(user: CurrentUser) -> User:
    """The signed-in user if they are an admin; 403 otherwise."""
    if user.role != UserRole.ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, ADMINS_ONLY)
    return user


AdminUser = Annotated[User, Depends(require_admin)]

"""FastAPI dependencies for sign-in, and admin "view as" (S-15.2)."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated

import redis
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.admin.spending import as_app_admin
from app.admin.view_as import ViewAs, ViewAsStore, is_view_as_allowed
from app.admin.views import ADMIN_VIEWS, USER_TABLES, Source
from app.auth.e2e import is_e2e_account
from app.auth.lockout import LoginLockout
from app.auth.sessions import SessionStore
from app.auth.temporary import CHOOSE_PASSWORD, is_temporary_password_allowed
from app.config import get_settings
from app.db import get_db, scope_to_user
from app.models import User, UserRole, UserStatus
from app.redis_client import get_redis

NOT_SIGNED_IN = "Not signed in."
ADMINS_ONLY = "Only admins can do this."
NOT_WHILE_VIEWING = "Not available while viewing as another user."
VIEWED_USER_GONE = "The user you were viewing no longer exists."


def get_session_store(client: Annotated[redis.Redis, Depends(get_redis)]) -> SessionStore:
    settings = get_settings()
    return SessionStore(client, settings.session_ttl_seconds, settings.session_max_age_seconds)


def get_view_as_store(client: Annotated[redis.Redis, Depends(get_redis)]) -> ViewAsStore:
    return ViewAsStore(client, get_settings().session_ttl_seconds)


def get_lockout(client: Annotated[redis.Redis, Depends(get_redis)]) -> LoginLockout:
    settings = get_settings()
    return LoginLockout(
        client,
        settings.login_max_failures,
        settings.login_max_failures_all_ips,
        settings.login_lockout_seconds,
    )


def get_current_user(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    sessions: Annotated[SessionStore, Depends(get_session_store)],
    view_as_store: Annotated[ViewAsStore, Depends(get_view_as_store)],
) -> User:
    """The signed-in, active user; 401 otherwise. A disabled user's session is ended, and so is
    an end-to-end test account's outside the e2e stack (REVIEW H1).

    Scopes the request's database session to this user (`SET LOCAL app.user_id` in each
    transaction), so row-level security shows only their rows for the rest of the request.

    A user who still has a temporary password gets 403 from every endpoint not marked with
    `@temporary_password_allowed` (S-34.27).

    While an admin's session is viewing as another user (S-15.2), only endpoints marked with
    `@view_as_allowed` answer; every other one gets 403. The view-as is kept on `request.state`."""
    token = request.cookies.get(get_settings().session_cookie_name)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, NOT_SIGNED_IN)
    user_id = sessions.get(token)
    user = db.get(User, user_id) if user_id else None
    if (
        user is None
        or user.status != UserStatus.ACTIVE
        or (is_e2e_account(user.email) and not get_settings().e2e_stack)  # REVIEW H1
    ):
        sessions.delete(token)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, NOT_SIGNED_IN)
    endpoint = request.scope.get("endpoint")
    if user.must_change_password and not is_temporary_password_allowed(endpoint):
        raise HTTPException(status.HTTP_403_FORBIDDEN, CHOOSE_PASSWORD)
    scope_to_user(db, user.id)
    view_as = view_as_store.get(token)
    if view_as is not None and user.role != UserRole.ADMIN:  # no longer an admin
        view_as_store.end(token)
        view_as = None
    request.state.view_as = view_as
    if view_as is not None and not is_view_as_allowed(endpoint):
        raise HTTPException(status.HTTP_403_FORBIDDEN, NOT_WHILE_VIEWING)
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


def current_view_as(request: Request) -> ViewAs | None:
    """The view-as of this request, as `get_current_user` found it (None when not viewing)."""
    view_as: ViewAs | None = getattr(request.state, "view_as", None)
    return view_as


@dataclass(frozen=True)
class SpendingScope:
    """Whose spending a read shows, and where it reads it from: the signed-in user's own tables,
    or, during view-as, the viewed user's rows in the admin spending views (S-15.2)."""

    user_id: uuid.UUID
    display_currency: str
    source: Source

    @property
    def read_only(self) -> bool:
        return self.source.views

    @contextmanager
    def reading(self, db: Session) -> Iterator[Session]:
        """Run the reads in the block: as they are for a user, or as `app_admin` in a transaction
        of their own for view-as, so the database refuses anything outside the views."""
        if not self.source.views:
            yield db
            return
        with as_app_admin(db):
            yield db


def get_spending_scope(
    request: Request, user: CurrentUser, db: Annotated[Session, Depends(get_db)]
) -> SpendingScope:
    view_as = current_view_as(request)
    if view_as is None:
        return SpendingScope(user.id, user.display_currency, USER_TABLES)
    viewed = db.get(User, view_as.user_id)
    if viewed is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, VIEWED_USER_GONE)
    return SpendingScope(viewed.id, viewed.display_currency, ADMIN_VIEWS)


Spending = Annotated[SpendingScope, Depends(get_spending_scope)]

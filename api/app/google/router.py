"""Connecting Google accounts (S-30.2, architecture §8.2, docs/setup/google.md).

    POST   /oauth/google/start      a Google sign-in address for the signed-in user ({"url": ...});
                                    `?account=<id>` reconnects that account (S-30.3)
    GET    /oauth/google/callback   Google sends the browser back here; redirects to Settings
    GET    /connected-accounts      the user's connected accounts: address, status, last sync
    DELETE /connected-accounts/{id}?documents=keep|delete
                                    disconnect: revoke at Google, delete the token, and keep or
                                    delete the documents imported from it (S-30.3)

The callback finishes only for the signed-in user who started the sign-in: the `state` is tied to
them, can be used once and expires after ten minutes, and the PKCE verifier never leaves the
server. Otherwise a sign-in started by someone else could connect their Gmail to this user (or this
user's Gmail to theirs). The callback always redirects to `/settings?google=<result>`, where
`<result>` is one of `Result`; on success `&account=<id>` names the connected account.

No answer ever carries a token. The user's own data only: none of these answers while an admin
views as a user (§13).
"""

import logging
import uuid
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlencode

import redis
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi import status as http
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.admin.view_as import ViewAsStore
from app.auth.deps import (
    CurrentUser,
    UserDB,
    get_current_user,
    get_session_store,
    get_view_as_store,
)
from app.auth.sessions import SessionStore
from app.db import get_db
from app.google.oauth import (
    GMAIL_API_DISABLED,
    GMAIL_READONLY,
    GoogleError,
    Http,
    PendingStore,
    UrllibHttp,
    authorization_url,
)
from app.google.service import (
    configured,
    disconnect,
    get_connection,
    google_client,
    list_connections,
    save_connection,
)
from app.models import ConnectedAccount, User
from app.ratelimit import limit_tokens
from app.redis_client import get_redis
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

router = APIRouter(tags=["google"], responses={401: {}})

CALLBACK_PATH = "/oauth/google/callback"

NOT_CONFIGURED = "Google isn't set up yet. Ask your admin to follow docs/setup/google.md."
NOT_FOUND = "This account isn't connected."
REVOKE_FAILED = "Google couldn't be reached to remove access. Nothing was changed. Try again."

Result = Literal[
    "connected",  # done
    "denied",  # the user said no on Google's screen
    "scope",  # the user unticked Gmail access
    "expired",  # unknown, used or expired state: start again
    "wrong_user",  # signed out, or signed in as someone other than who started
    "gmail_api_off",  # the Gmail API isn't enabled in the Google Cloud project
    "failed",  # Google refused the code, or answered something unexpected
    "not_configured",  # GOOGLE_* settings missing
]


class StartOut(BaseModel):
    url: str


class ConnectedAccountOut(BaseModel):
    """A connected account, without its token."""

    id: uuid.UUID
    provider: str
    email: str
    status: str
    connected_at: datetime
    last_sync_at: datetime | None
    # How the last Gmail sync went (S-32.3): `ok` or `failed` (with a message), None before one.
    sync_status: str | None
    sync_error: str | None

    @classmethod
    def of(cls, row: ConnectedAccount) -> "ConnectedAccountOut":
        return cls(
            id=row.id,
            provider=row.provider,
            email=row.email,
            status=row.status,
            connected_at=row.connected_at,
            last_sync_at=row.last_sync_at,
            sync_status=row.sync_status,
            sync_error=row.sync_error,
        )


class HideCallbackQuery(logging.Filter):
    """Drops the callback's query (`code`, `state`) from uvicorn's access log lines, which
    otherwise show every request's full path. Installed by `app.main.create_app`."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if (
            isinstance(args, tuple)
            and len(args) >= 3
            and isinstance(args[2], str)
            and args[2].startswith(CALLBACK_PATH + "?")
        ):
            record.args = (*args[:2], CALLBACK_PATH, *args[3:])
        return True


def hide_callback_query_in_access_log() -> None:
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, HideCallbackQuery) for f in access.filters):
        access.addFilter(HideCallbackQuery())


def get_pending_store(client: Annotated[redis.Redis, Depends(get_redis)]) -> PendingStore:
    return PendingStore(client)


def get_google_http() -> Http:
    """How requests reach Google. Tests override this dependency; nothing else calls Google."""
    return UrllibHttp()


@router.get("/connected-accounts", response_model=list[ConnectedAccountOut])
def get_connected_accounts(user: CurrentUser, db: UserDB) -> list[ConnectedAccountOut]:
    return [ConnectedAccountOut.of(row) for row in list_connections(db, user.id)]


@router.delete(
    "/connected-accounts/{account_id}",
    status_code=http.HTTP_204_NO_CONTENT,
    responses={404: {}, 502: {}, 503: {}},
)
def remove_connected_account(
    account_id: uuid.UUID,
    documents: Literal["keep", "delete"],
    user: CurrentUser,
    db: UserDB,
    storage: Annotated[Storage, Depends(get_storage)],
    google_http: Annotated[Http, Depends(get_google_http)],
) -> None:
    """Disconnect: revoke the access at Google, delete the token, and keep or delete the
    documents imported from the account. If Google can't confirm the revoke, nothing changes."""
    account = get_connection(db, user.id, account_id)
    if account is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    google = google_client(google_http)
    if google is None:
        raise HTTPException(http.HTTP_503_SERVICE_UNAVAILABLE, NOT_CONFIGURED)
    try:
        disconnect(db, storage, account, google, delete_documents=documents == "delete")
    except GoogleError as exc:
        log.warning("Google disconnect failed: connected_account=%s: %s", account_id, exc)
        raise HTTPException(http.HTTP_502_BAD_GATEWAY, REVOKE_FAILED) from None


@router.post(
    "/oauth/google/start",
    response_model=StartOut,
    responses={404: {}, 429: {}, 503: {}},
    dependencies=[Depends(limit_tokens)],
)
def start(
    user: CurrentUser,
    db: UserDB,
    pending: Annotated[PendingStore, Depends(get_pending_store)],
    account: uuid.UUID | None = None,
) -> StartOut:
    found = configured()
    if found is None:
        raise HTTPException(http.HTTP_503_SERVICE_UNAVAILABLE, NOT_CONFIGURED)
    client_id, _secret, redirect_uri = found
    login_hint = None
    if account is not None:  # reconnecting: Google's screen picks that address
        row = get_connection(db, user.id, account)
        if row is None:
            raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
        login_hint = row.email
    state, verifier = pending.begin(user.id)
    return StartOut(
        url=authorization_url(
            client_id=client_id,
            redirect_uri=redirect_uri,
            state=state,
            verifier=verifier,
            login_hint=login_hint,
        )
    )


def _back_to_settings(result: Result, account_id: uuid.UUID | None = None) -> RedirectResponse:
    params = {"google": result} | ({"account": str(account_id)} if account_id else {})
    # Relative: the browser stays on the hostname Google sent it back to (the tunnel's).
    return RedirectResponse(
        f"/settings?{urlencode(params)}#connected-accounts", status_code=http.HTTP_303_SEE_OTHER
    )


def _signed_in_user(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    sessions: Annotated[SessionStore, Depends(get_session_store)],
    view_as: Annotated[ViewAsStore, Depends(get_view_as_store)],
) -> User | None:
    """The signed-in user, or None (signed out, disabled, or an admin viewing as a user): the
    callback answers a browser, so it redirects instead of answering 401 or 403."""
    try:
        return get_current_user(request, db, sessions, view_as)
    except HTTPException:
        return None


@router.get(CALLBACK_PATH, status_code=http.HTTP_303_SEE_OTHER)
def callback(
    user: Annotated[User | None, Depends(_signed_in_user)],
    db: Annotated[Session, Depends(get_db)],
    pending_store: Annotated[PendingStore, Depends(get_pending_store)],
    google_http: Annotated[Http, Depends(get_google_http)],
    state: str = "",
    code: str = "",
    error: str = "",
) -> RedirectResponse:
    # Taken first, whatever happens next: a state works once.
    pending = pending_store.take(state)
    if pending is None:
        return _back_to_settings("expired")
    if user is None or user.id != pending.user_id:
        log.warning("Google sign-in refused: the callback's user didn't start it")
        return _back_to_settings("wrong_user")
    if error:
        return _back_to_settings("denied" if error == "access_denied" else "failed")
    if not code:
        return _back_to_settings("failed")
    google = google_client(google_http)
    if google is None:
        return _back_to_settings("not_configured")
    try:
        tokens = google.exchange_code(code, pending.code_verifier)
        if GMAIL_READONLY not in tokens.scopes:
            return _back_to_settings("scope")
        if tokens.refresh_token is None:
            raise GoogleError("Google's token answer has no refresh token")
        email = google.account_email(tokens.access_token)
    except GoogleError as exc:
        log.warning("Google sign-in failed: %s", exc)
        return _back_to_settings("gmail_api_off" if exc.reasons & GMAIL_API_DISABLED else "failed")
    row = save_connection(
        db, user.id, email=email, refresh_token=tokens.refresh_token, scopes=tokens.scopes
    )
    db.commit()
    log.info("Google account connected: connected_account=%s", row.id)
    return _back_to_settings("connected", row.id)

"""Connected Google accounts: saving, listing, token health and disconnecting (S-30.2, S-30.3,
architecture §8.2).

Every function takes a session scoped to the user (row-level security) and their id, except
`check_all`, which runs as the system and opens one scoped session per user.

Token health: `access_token` turns the stored refresh token into an access token. When Google
answers `invalid_grant` (the access was revoked, or expired after 7 days in Testing mode), the
account becomes `needs_reconnect` and the user gets one notification; the account stays in that
state until the user reconnects it (`save_connection`), which keeps its sync position. The hourly
job `check_all` does this for every connected account, so the user hears of it before a sync fails.
"""

import datetime as dt
import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.crypto import decrypt, encrypt
from app.db import get_sessionmaker, user_session
from app.documents.service import delete_document
from app.google.oauth import INVALID_GRANT, INVALID_TOKEN, GoogleClient, GoogleError, Http
from app.models import (
    ConnectedAccount,
    ConnectedProvider,
    ConnectionStatus,
    Document,
    User,
    UserStatus,
)
from app.notifications.service import notify
from app.storage import Storage

log = logging.getLogger(__name__)

RECONNECT_LINK = "/settings#connected-accounts"
NOTIFICATION_TYPE = "gmail_reconnect"


class NeedsReconnect(Exception):
    """Google no longer accepts the account's refresh token; the user must reconnect."""


def configured(settings: Settings | None = None) -> tuple[str, str, str] | None:
    """Client id, secret and redirect address, when all three are set."""
    settings = settings or get_settings()
    if not (settings.google_client_id and settings.google_client_secret):
        return None
    if settings.google_redirect_uri is None:
        return None
    return (
        settings.google_client_id,
        settings.google_client_secret.get_secret_value(),
        str(settings.google_redirect_uri),
    )


def google_client(http: Http) -> GoogleClient | None:
    """A client for Google with the app's credentials, or None when Google isn't set up."""
    found = configured()
    if found is None:
        return None
    client_id, secret, redirect_uri = found
    return GoogleClient(http, client_id=client_id, client_secret=secret, redirect_uri=redirect_uri)


def save_connection(
    db: Session, user_id: uuid.UUID, *, email: str, refresh_token: str, scopes: frozenset[str]
) -> ConnectedAccount:
    """Store a Google account's refresh token, encrypted. Connecting the same address again
    replaces its token and marks it connected, keeping its sync position (reconnecting); another
    address adds a row."""
    row = db.scalars(
        select(ConnectedAccount).where(
            ConnectedAccount.user_id == user_id,
            ConnectedAccount.provider == ConnectedProvider.GOOGLE,
            func.lower(ConnectedAccount.email) == email.lower(),
        )
    ).one_or_none()
    if row is None:
        row = ConnectedAccount(user_id=user_id, provider=ConnectedProvider.GOOGLE, email=email)
        db.add(row)
    row.encrypted_refresh_token = encrypt(refresh_token)
    row.scopes = " ".join(sorted(scopes))
    row.status = ConnectionStatus.CONNECTED
    row.connected_at = dt.datetime.now(dt.UTC)
    db.flush()
    db.refresh(row)
    return row


def list_connections(db: Session, user_id: uuid.UUID) -> list[ConnectedAccount]:
    return list(
        db.scalars(
            select(ConnectedAccount)
            .where(ConnectedAccount.user_id == user_id)
            .order_by(ConnectedAccount.connected_at, ConnectedAccount.email)
        )
    )


def get_connection(
    db: Session, user_id: uuid.UUID, account_id: uuid.UUID
) -> ConnectedAccount | None:
    return db.scalars(
        select(ConnectedAccount).where(
            ConnectedAccount.user_id == user_id, ConnectedAccount.id == account_id
        )
    ).one_or_none()


def mark_needs_reconnect(db: Session, account: ConnectedAccount) -> bool:
    """Set the account to `needs_reconnect` and notify its user, once: an account already in that
    state changes nothing. True when it changed. Saved with the caller's commit."""
    if account.status == ConnectionStatus.NEEDS_RECONNECT:
        return False
    account.status = ConnectionStatus.NEEDS_RECONNECT
    notify(
        db,
        account.user_id,
        "Reconnect Gmail",
        body=f"Google stopped giving access to {account.email}. "
        "Reconnect it to keep importing bills.",
        link=RECONNECT_LINK,
        type=NOTIFICATION_TYPE,
    )
    db.flush()
    log.info("Google account needs reconnecting: connected_account=%s", account.id)
    return True


def access_token(db: Session, account: ConnectedAccount, google: GoogleClient) -> str:
    """A fresh access token for the account. Raises `NeedsReconnect` (after marking the account
    and notifying its user) when Google refuses the refresh token, and `GoogleError` for any other
    failure, which leaves the account as it was. The caller commits."""
    if account.status == ConnectionStatus.NEEDS_RECONNECT:
        raise NeedsReconnect
    try:
        return google.refresh_access_token(decrypt(account.encrypted_refresh_token))
    except GoogleError as exc:
        if exc.code != INVALID_GRANT:
            raise
        mark_needs_reconnect(db, account)
        raise NeedsReconnect from None


def disconnect(
    db: Session,
    storage: Storage,
    account: ConnectedAccount,
    google: GoogleClient,
    *,
    delete_documents: bool,
) -> int:
    """Revoke the access at Google, then delete the token, and the account's imported documents
    when `delete_documents` (otherwise they are kept, unlinked). Returns how many documents were
    deleted. A token Google already dropped counts as revoked. Any other failure raises
    `GoogleError` before anything is deleted, so the user can try again. Commits."""
    try:
        google.revoke(decrypt(account.encrypted_refresh_token))
    except GoogleError as exc:
        if exc.code not in (INVALID_TOKEN, INVALID_GRANT):
            raise
    deleted = 0
    if delete_documents:
        ids = list(
            db.scalars(
                select(Document.id).where(
                    Document.user_id == account.user_id,
                    Document.connected_account_id == account.id,
                )
            )
        )
        for document_id in ids:
            # Looked up again: one deleted earlier may have taken this one with it (merged pages).
            document = db.scalars(
                select(Document).where(
                    Document.user_id == account.user_id, Document.id == document_id
                )
            ).one_or_none()
            if document is not None:
                delete_document(db, storage, document)  # commits
                deleted += 1
    account_id = account.id
    db.delete(account)
    db.commit()
    log.info(
        "Google account disconnected: connected_account=%s, documents deleted=%d",
        account_id,
        deleted,
    )
    return deleted


@dataclass
class CheckResult:
    checked: int = 0
    needs_reconnect: int = 0
    failed: int = 0


def check_all(http: Http) -> CheckResult:
    """Refresh the token of every connected account of every active user, one transaction per
    account: a refused token marks the account `needs_reconnect` and notifies its user. Other
    failures (Google unreachable) are logged and tried again next hour."""
    out = CheckResult()
    google = google_client(http)
    if google is None:
        log.info("Google token check skipped: Google isn't set up")
        return out
    with get_sessionmaker()() as db:
        users = list(
            db.scalars(select(User.id).where(User.status == UserStatus.ACTIVE).order_by(User.id))
        )
    for user_id in users:
        with user_session(user_id) as db:
            accounts = db.scalars(
                select(ConnectedAccount).where(
                    ConnectedAccount.user_id == user_id,
                    ConnectedAccount.status == ConnectionStatus.CONNECTED,
                )
            ).all()
            for account in accounts:
                out.checked += 1
                try:
                    access_token(db, account, google)
                except NeedsReconnect:
                    out.needs_reconnect += 1
                except GoogleError as exc:
                    out.failed += 1
                    log.warning(
                        "Google token check failed: connected_account=%s: %s", account.id, exc
                    )
                db.commit()
    log.info(
        "Google token check: %d checked, %d need reconnecting, %d failed",
        out.checked,
        out.needs_reconnect,
        out.failed,
    )
    return out

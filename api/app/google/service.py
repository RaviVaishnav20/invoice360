"""Connected Google accounts: saving and listing (S-30.2, architecture §8.2).

Every function takes a session scoped to the user (row-level security) and their id.
"""

import datetime as dt
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.crypto import encrypt
from app.models import ConnectedAccount, ConnectedProvider, ConnectionStatus


def save_connection(
    db: Session, user_id: uuid.UUID, *, email: str, refresh_token: str, scopes: frozenset[str]
) -> ConnectedAccount:
    """Store a Google account's refresh token, encrypted. Connecting the same address again
    replaces its token and marks it connected; another address adds a row."""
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

"""Personal upload tokens for the iOS Shortcut (S-16.4, architecture §7, §15).

A token is `i360_` followed by 32 random bytes, URL-safe. Only its SHA-256 is stored: it has enough
entropy that a slow hash adds nothing. The token is returned once, when it is made, and never
logged. Revoking deletes the row, so the token stops working at once.
"""

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from app.db import acting_for, scope_to_user
from app.models import UploadToken, User, UserStatus

PREFIX = "i360_"
MAX_TOKENS = 10
MAX_LABEL = 100


class TokenLimit(Exception):
    pass


@dataclass(frozen=True)
class NewToken:
    row: UploadToken
    token: str  # shown once


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_token(db: Session, user_id: uuid.UUID, label: str) -> NewToken:
    """Make a token for `user_id` and commit. `db` must be scoped to that user."""
    count = db.scalar(
        select(func.count()).select_from(UploadToken).where(UploadToken.user_id == user_id)
    )
    if (count or 0) >= MAX_TOKENS:
        raise TokenLimit(f"You can have at most {MAX_TOKENS} tokens. Revoke one first.")
    token = PREFIX + secrets.token_urlsafe(32)
    row = UploadToken(user_id=user_id, label=label, token_hash=hash_token(token))
    db.add(row)
    db.commit()
    db.refresh(row)
    return NewToken(row, token)


def list_tokens(db: Session, user_id: uuid.UUID) -> list[UploadToken]:
    return list(
        db.scalars(
            select(UploadToken)
            .where(UploadToken.user_id == user_id)
            .order_by(UploadToken.created_at.desc(), UploadToken.id)
        )
    )


def revoke_token(db: Session, user_id: uuid.UUID, token_id: uuid.UUID) -> bool:
    """Delete the token; False when the user has no token with this id."""
    row = db.scalar(
        select(UploadToken).where(UploadToken.id == token_id, UploadToken.user_id == user_id)
    )
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


def revoke_all_tokens(db: Session, user_id: uuid.UUID) -> None:
    """Delete every token of `user_id`, in the caller's transaction (not committed). For an admin's
    password reset, whose session is scoped to the admin."""
    with acting_for(db, user_id):
        db.execute(delete(UploadToken).where(UploadToken.user_id == user_id))


def authenticate(db: Session, token: str) -> User | None:
    """The active owner of `token`, or None. On success `db` is scoped to the owner and the
    token's `last_used_at` is updated (committed)."""
    if not token.startswith(PREFIX) or len(token) > 200:
        return None
    token_hash = hash_token(token)
    owner_id = db.scalar(text("SELECT upload_token_owner(:hash)"), {"hash": token_hash})
    if owner_id is None:
        return None
    user = db.get(User, owner_id)
    if user is None or user.status != UserStatus.ACTIVE:
        return None
    scope_to_user(db, user.id)
    row = db.scalar(
        select(UploadToken).where(
            UploadToken.token_hash == token_hash, UploadToken.user_id == user.id
        )
    )
    if row is None:  # revoked in the meantime
        return None
    row.last_used_at = datetime.now(UTC)
    db.commit()
    return user

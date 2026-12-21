"""Admin "view as": an admin's session showing one user's spending, read-only (S-15.2, §13).

While a session is viewing as a user:

- Only endpoints marked with `@view_as_allowed` answer: the spending reads (Overview, Invoices,
  Recurring and its product prices), `GET /auth/me`, and ending view-as. Every other endpoint,
  every write included, returns 403 (`app.auth.deps.get_current_user`). The list is
  deny-by-default, so a new endpoint is closed until someone marks it.
- The spending reads run as `app_admin` on the `admin_spending_*` views (`app.admin.views`).
- Starting and ending are written to the audit log (`view_as.start`, `view_as.end`).

The state lives in Redis next to the session, under the SHA-256 of the session token, with the
session's sliding expiry.
"""

import datetime as dt
import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import redis
from sqlalchemy.orm import Session

from app.audit import record
from app.models import AuditAction, User

_PREFIX = "view_as:"
_ALLOWED = "_view_as_allowed"


def view_as_allowed[F: Callable[..., Any]](endpoint: F) -> F:
    """Mark an endpoint as available during view-as. Only spending reads and the endpoints that
    end view-as or describe the session may carry it."""
    setattr(endpoint, _ALLOWED, True)
    return endpoint


def is_view_as_allowed(endpoint: object) -> bool:
    return getattr(endpoint, _ALLOWED, False) is True


@dataclass(frozen=True)
class ViewAs:
    user_id: uuid.UUID
    started_at: dt.datetime

    def duration_seconds(self, now: dt.datetime | None = None) -> int:
        return max(0, int(((now or dt.datetime.now(dt.UTC)) - self.started_at).total_seconds()))


def _key(token: str) -> str:
    return _PREFIX + hashlib.sha256(token.encode()).hexdigest()


def _parse(value: bytes | str | None) -> ViewAs | None:
    if value is None:
        return None
    try:
        data = json.loads(value)
        return ViewAs(uuid.UUID(data["user_id"]), dt.datetime.fromisoformat(data["started_at"]))
    except (ValueError, KeyError, TypeError):
        return None


class ViewAsStore:
    def __init__(self, client: redis.Redis, ttl_seconds: int) -> None:
        self._redis = client
        self._ttl = ttl_seconds

    def start(self, token: str, user_id: uuid.UUID) -> ViewAs:
        state = ViewAs(user_id, dt.datetime.now(dt.UTC))
        payload = {"user_id": str(user_id), "started_at": state.started_at.isoformat()}
        self._redis.set(_key(token), json.dumps(payload), ex=self._ttl)
        return state

    def get(self, token: str) -> ViewAs | None:
        """The session's view-as, renewing its expiry with the session's; None when not viewing."""
        return _parse(self._redis.getex(_key(token), ex=self._ttl))

    def peek(self, token: str) -> ViewAs | None:
        """Like `get`, without renewing the expiry."""
        return _parse(self._redis.get(_key(token)))

    def end(self, token: str) -> ViewAs | None:
        """Stop viewing; returns what was being viewed, if anything."""
        return _parse(self._redis.getdel(_key(token)))


def finish(db: Session, store: ViewAsStore, token: str, actor: User | None) -> ViewAs | None:
    """End the session's view-as, if any, and write `view_as.end` to the audit log (committed).
    Returns what was being viewed."""
    state = store.end(token)
    if state is None:
        return None
    record(
        db,
        actor,
        AuditAction.VIEW_AS_END,
        db.get(User, state.user_id),
        {"duration_seconds": state.duration_seconds()},
    )
    db.commit()
    return state

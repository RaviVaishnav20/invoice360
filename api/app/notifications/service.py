"""Create notifications (S-2.4). Scripts and background jobs call `notify`; users only read them."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_sessionmaker, scoped_user_id, user_session
from app.models import Notification, User, UserRole, UserStatus

MAX_TITLE_LENGTH = 200
MAX_LINK_LENGTH = 500


class NotificationError(ValueError):
    """The notification can't be created as given."""


def check_link(link: str | None) -> str | None:
    """An in-app path such as `/invoices/123`, or None. Full URLs, protocol-relative `//host`
    paths, backslashes and control characters are refused, so a link can never leave the app or
    run script."""
    if link is None or not link.strip():
        return None
    link = link.strip()
    if (
        not link.startswith("/")
        or link.startswith("//")
        or "\\" in link
        or len(link) > MAX_LINK_LENGTH
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in link)
    ):
        raise NotificationError("The link must be an in-app path such as /invoices.")
    return link


def notify(
    db: Session,
    user_id: uuid.UUID,
    title: str,
    body: str | None = None,
    link: str | None = None,
    type: str = "info",
) -> Notification:
    """Add a notification for `user_id` to the session; it is saved with the caller's commit.
    `db` must be scoped to that user (`user_session`), because row-level security accepts only the
    scoped user's rows. Never put passwords, tokens or document content in it."""
    if scoped_user_id(db) != user_id:
        raise NotificationError("The session must be scoped to the user being notified.")
    title = title.strip()
    if not title or len(title) > MAX_TITLE_LENGTH:
        raise NotificationError(f"The title must be 1 to {MAX_TITLE_LENGTH} characters.")
    notification = Notification(
        user_id=user_id,
        type=type,
        title=title,
        body=(body or "").strip() or None,
        link=check_link(link),
    )
    db.add(notification)
    return notification


def notify_admins(
    title: str, body: str | None = None, link: str | None = None, type: str = "info"
) -> int:
    """Notify every active admin, each in a session scoped to that admin, and commit. For
    background jobs that run as the system. Returns how many admins were notified."""
    with get_sessionmaker()() as db:
        admins = list(
            db.scalars(
                select(User.id).where(User.role == UserRole.ADMIN, User.status == UserStatus.ACTIVE)
            )
        )
    for admin_id in admins:
        with user_session(admin_id) as db:
            notify(db, admin_id, title, body=body, link=link, type=type)
            db.commit()
    return len(admins)

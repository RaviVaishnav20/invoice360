"""GET /notifications, POST /notifications/{id}/read, POST /notifications/read-all (S-2.4).

Every query runs in the request's session, which is scoped to the signed-in user, so row-level
security already limits it to their notifications. The explicit `user_id` filters are a second
layer, not the only one.
"""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, update

from app.auth.deps import CurrentUser, UserDB
from app.models import Notification

router = APIRouter(prefix="/notifications", tags=["notifications"], responses={401: {}})

NOT_FOUND = "Notification not found."


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    type: str
    title: str
    body: str | None
    link: str | None
    read_at: datetime | None
    created_at: datetime


class NotificationList(BaseModel):
    items: list[NotificationOut]
    unread_count: int


@router.get("", response_model=NotificationList)
def list_notifications(
    user: CurrentUser, db: UserDB, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> NotificationList:
    """The newest notifications, and how many are unread in total."""
    items = db.scalars(
        select(Notification)
        .where(Notification.user_id == user.id)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(limit)
    ).all()
    unread = db.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.user_id == user.id, Notification.read_at.is_(None))
    )
    return NotificationList(
        items=[NotificationOut.model_validate(n) for n in items], unread_count=unread or 0
    )


@router.post("/read-all", status_code=status.HTTP_204_NO_CONTENT)
def mark_all_read(user: CurrentUser, db: UserDB) -> None:
    db.execute(
        update(Notification)
        .where(Notification.user_id == user.id, Notification.read_at.is_(None))
        .values(read_at=func.now())
    )
    db.commit()


@router.post("/{notification_id}/read", response_model=NotificationOut, responses={404: {}})
def mark_read(notification_id: uuid.UUID, user: CurrentUser, db: UserDB) -> Notification:
    """Mark one notification as read; reading it again keeps the first time."""
    notification = db.scalar(
        select(Notification).where(
            Notification.id == notification_id, Notification.user_id == user.id
        )
    )
    if notification is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOT_FOUND)
    if notification.read_at is None:
        notification.read_at = datetime.now(UTC)
        db.commit()
    return notification

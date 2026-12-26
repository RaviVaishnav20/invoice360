"""Audit log of admin actions (architecture §13, §16).

Like `users`, this isn't a user-owned table: it records what admins did to accounts and is read
only through admin endpoints, so it has no row-level security policy. `details` must never hold a
password, token or document content.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class AuditAction(StrEnum):
    USER_CREATE = "user.create"
    USER_DISABLE = "user.disable"
    USER_ENABLE = "user.enable"
    USER_RESET_PASSWORD = "user.reset_password"  # noqa: S105 - an action name, not a password
    USER_ROLE_CHANGE = "user.role_change"
    USER_AI_BUDGET = "user.ai_budget"  # set, changed or removed a monthly AI budget (S-33.2)
    DOCUMENT_RETRY = "document.retry"
    TYPE_VERSION_CREATE = "type.version_create"
    TYPE_ACTIVATE = "type.activate"
    TYPE_ACTIVATE_OVERRIDE = "type.activate_override"  # switched on over a refused gate (S-33.1)
    TYPE_ROLLBACK = "type.rollback"
    TYPE_AUTO_ACTIVATE = "type.auto_activate"  # the background test switched a version on
    TYPE_AUTO_ROLLBACK = "type.auto_rollback"  # the watchdog rolled a version back
    TYPE_ALIAS_ADD = "type.alias_add"
    TYPE_ALIAS_REMOVE = "type.alias_remove"
    FX_RATE_SET = "fx.rate_set"
    FX_RATE_DELETE = "fx.rate_delete"
    CATEGORY_CREATE = "category.create"
    CATEGORY_UPDATE = "category.update"
    CATEGORY_DELETE = "category.delete"
    VIEW_AS_START = "view_as.start"  # an admin began viewing a user's spending (S-15.2)
    VIEW_AS_END = "view_as.end"
    EXPORT_SPENDING = "export.spending"  # an admin exported a viewed user's spending (S-33.4)
    ACCOUNT_MERGE = "account.merge"  # a user merged one of their accounts into another (S-34.18)


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_at", "at"),)

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    # NULL: the system (the type watchdog, the background test), S-11.4.
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(64))
    target_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

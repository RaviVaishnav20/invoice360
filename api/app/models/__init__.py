"""ORM models. Import every model here so Alembic sees it in Base.metadata."""

from app.models.audit import AuditAction, AuditLog
from app.models.document import (
    Batch,
    Document,
    DocumentEvent,
    DocumentPage,
    DocumentStatus,
    SourceChannel,
)
from app.models.llm_call import LLMCall, LLMCallStatus
from app.models.notification import Notification
from app.models.user import User, UserRole, UserStatus

__all__ = [
    "AuditAction",
    "AuditLog",
    "Batch",
    "Document",
    "DocumentEvent",
    "DocumentPage",
    "DocumentStatus",
    "LLMCall",
    "LLMCallStatus",
    "Notification",
    "SourceChannel",
    "User",
    "UserRole",
    "UserStatus",
]

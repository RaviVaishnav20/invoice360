"""Write entries to the audit log (architecture §13)."""

from typing import Any

from sqlalchemy.orm import Session

from app.models import AuditAction, AuditLog, User


def record(
    db: Session,
    actor: User | None,
    action: AuditAction,
    target: User | None = None,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    """Add an audit entry to the session; it is saved with the caller's commit, so the action and
    its entry succeed or fail together. Never put passwords, tokens or document content in
    `details`. `actor=None` records the system (a background job, S-11.4)."""
    entry = AuditLog(
        actor_id=actor.id if actor else None,
        action=action.value,
        target_user_id=target.id if target else None,
        details=details or {},
    )
    db.add(entry)
    return entry

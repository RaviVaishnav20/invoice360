"""Admin user management and audit log (S-2.3), retry of failed documents (S-5.1),
"view as" a user (S-15.2), and AI cost with per-user budgets (S-33.2), §13, §14.

Failed documents are listed through database functions that return no document details (no
filename, type or content), so the admin never sees what a user uploaded.

Every endpoint needs an admin (403 for a user, 401 signed out). Every change is written to the
audit log in the same transaction. Admins can't disable or demote themselves, so the app is never
left without an admin by accident.
"""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from app.admin.ai_costs import ai_costs
from app.admin.spending import UserActivity, user_activity
from app.admin.view_as import ViewAsStore, finish, view_as_allowed
from app.audit import record
from app.auth.deps import AdminUser, get_lockout, get_session_store, get_view_as_store
from app.auth.lockout import LoginLockout
from app.auth.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, hash_password
from app.auth.router import normalize_email
from app.auth.sessions import SessionStore
from app.backup import backup_status
from app.budget import service as budget
from app.budget.tasks import queue_resume
from app.config import get_settings
from app.db import get_db
from app.documents.states import publish
from app.models import AuditAction, AuditLog, DocumentStatus, User, UserRole, UserStatus
from app.pipeline.tasks import start_pipeline
from app.upload_tokens.service import revoke_all_tokens

router = APIRouter(prefix="/admin", tags=["admin"], responses={401: {}, 403: {}})

USER_NOT_FOUND = "User not found."
EMAIL_TAKEN = "A user with this email already exists."
NOT_YOURSELF = "You can't do this to your own account."
NOT_FAILED = "No failed document with this ID."

DB = Annotated[Session, Depends(get_db)]
Sessions = Annotated[SessionStore, Depends(get_session_store)]
ViewAsStoreDep = Annotated[ViewAsStore, Depends(get_view_as_store)]


class AdminUserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    display_name: str
    role: UserRole
    status: UserStatus
    must_change_password: bool
    created_at: datetime


class UserOverviewOut(BaseModel):
    """A user's activity for the admin (S-15.1): spending figures only (§13)."""

    id: uuid.UUID
    display_name: str
    email: str
    role: UserRole
    status: UserStatus
    is_demo: bool
    invoice_count: int
    spend_this_month_aed: Decimal
    needs_review: int
    last_upload_at: datetime | None


class BudgetRequest(BaseModel):
    """A monthly AI budget in AED, or null for no cap (S-33.2)."""

    budget_aed: Decimal | None = Field(gt=0, max_digits=12, decimal_places=2)


class BudgetOut(BaseModel):
    user_id: uuid.UUID
    budget_aed: Decimal | None


class CostSliceOut(BaseModel):
    cost_aed: Decimal
    calls: int


class StageCostOut(CostSliceOut):
    stage: str


class ProviderCostOut(CostSliceOut):
    provider: str
    model: str


class MonthCostOut(CostSliceOut):
    month: date


class FailedCallsOut(BaseModel):
    """Failed calls of one kind in the month, with the provider's error code only (S-34.23)."""

    stage: str
    provider: str
    model: str
    status: str
    http_status: int | None
    error_code: str | None
    calls: int
    last_at: datetime


class UserCostOut(CostSliceOut):
    """One user's AI cost for the month (`user_id` None: system calls, no user)."""

    user_id: uuid.UUID | None
    display_name: str
    email: str | None
    documents: int
    avg_per_document_aed: Decimal | None
    budget_aed: Decimal | None
    budget_reached: bool
    paused_documents: int


class AICostsOut(BaseModel):
    month: date
    cost_aed: Decimal
    cost_usd: Decimal
    calls: int
    failed_calls: int
    # Calls whose deployment has no price in LLM_PRICES: counted, with no cost.
    unpriced_calls: int
    documents: int
    avg_per_document_aed: Decimal | None
    users: list[UserCostOut]
    stages: list[StageCostOut]
    providers: list[ProviderCostOut]
    months: list[MonthCostOut]
    failures: list[FailedCallsOut]


class TemporaryPassword(BaseModel):
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


class CreateUserRequest(TemporaryPassword):
    email: str = Field(min_length=3, max_length=320, pattern=r"^\s*[^@\s]+@[^@\s]+\.[^@\s]+\s*$")
    display_name: str = Field(min_length=1, max_length=200)
    role: UserRole = UserRole.USER


class RoleRequest(BaseModel):
    role: UserRole


SYSTEM_ACTOR = "System"


class AuditEntryOut(BaseModel):
    id: uuid.UUID
    at: datetime
    action: str
    actor_name: str  # "System" for an automatic change (S-11.4)
    actor_email: str | None
    target_name: str | None
    target_email: str | None
    details: dict[str, Any]


class FailedDocumentOut(BaseModel):
    """A failed document as the admin sees it: no filename, type or content (§13)."""

    document_id: uuid.UUID
    user_id: uuid.UUID
    user_name: str
    stage: str | None
    error: str | None
    failed_at: datetime


def _get_user(db: Session, user_id: uuid.UUID) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, USER_NOT_FOUND)
    return user


def _not_self(admin: User, target: User) -> None:
    if admin.id == target.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, NOT_YOURSELF)


@router.get("/users", response_model=list[AdminUserOut])
def list_users(admin: AdminUser, db: DB) -> list[User]:
    return list(db.scalars(select(User).order_by(User.created_at, User.email)))


@router.get("/users/overview", response_model=list[UserOverviewOut])
def users_overview(admin: AdminUser, db: DB) -> list[UserOverviewOut]:
    """Every user with their invoice count, spend this month (AED), needs-review count and last
    upload, as on their own Overview. The figures are read as app_admin (`app.admin.spending`)."""
    users = db.execute(
        select(
            User.id, User.display_name, User.email, User.role, User.status, User.is_demo
        ).order_by(User.created_at, User.email)
    ).all()
    db.commit()
    activity = user_activity(db)
    none = UserActivity()
    return [
        UserOverviewOut(
            id=u.id,
            display_name=u.display_name,
            email=u.email,
            role=u.role,
            status=u.status,
            is_demo=u.is_demo,
            invoice_count=(a := activity.get(u.id, none)).invoice_count,
            spend_this_month_aed=a.spend_this_month_aed,
            needs_review=a.needs_review,
            last_upload_at=a.last_upload_at,
        )
        for u in users
    ]


@router.post(
    "/users",
    response_model=AdminUserOut,
    status_code=status.HTTP_201_CREATED,
    responses={409: {}},
)
def create_user(body: CreateUserRequest, admin: AdminUser, db: DB) -> User:
    email = normalize_email(body.email)
    name = body.display_name.strip()
    if not name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Enter a name.")
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, EMAIL_TAKEN)
    user = User(
        email=email,
        display_name=name,
        password_hash=hash_password(body.password),
        role=body.role,
        status=UserStatus.ACTIVE,
        must_change_password=True,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError:  # created by a concurrent request
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, EMAIL_TAKEN) from None
    record(db, admin, AuditAction.USER_CREATE, user, {"email": email, "role": user.role})
    db.commit()
    return user


@router.post("/users/{user_id}/disable", response_model=AdminUserOut, responses={400: {}, 404: {}})
def disable_user(user_id: uuid.UUID, admin: AdminUser, db: DB, sessions: Sessions) -> User:
    user = _get_user(db, user_id)
    _not_self(admin, user)
    user.status = UserStatus.DISABLED
    record(db, admin, AuditAction.USER_DISABLE, user)
    db.commit()
    sessions.revoke_all(user.id)
    return user


@router.post("/users/{user_id}/enable", response_model=AdminUserOut, responses={404: {}})
def enable_user(user_id: uuid.UUID, admin: AdminUser, db: DB) -> User:
    user = _get_user(db, user_id)
    user.status = UserStatus.ACTIVE
    record(db, admin, AuditAction.USER_ENABLE, user)
    db.commit()
    return user


@router.post(
    "/users/{user_id}/reset-password",
    response_model=AdminUserOut,
    responses={400: {}, 404: {}},
)
def reset_password(
    user_id: uuid.UUID,
    body: TemporaryPassword,
    admin: AdminUser,
    db: DB,
    sessions: Sessions,
    lockout: Annotated[LoginLockout, Depends(get_lockout)],
) -> User:
    """Give the user a temporary password. Ends their sessions and deletes their upload tokens: a
    reset may follow a lost phone, so nothing from before it may still sign in or upload."""
    user = _get_user(db, user_id)
    # An admin's own password is changed in Settings, which asks for the current one.
    _not_self(admin, user)
    user.password_hash = hash_password(body.password)
    user.must_change_password = True
    record(db, admin, AuditAction.USER_RESET_PASSWORD, user)
    revoke_all_tokens(db, user.id)
    db.commit()
    sessions.revoke_all(user.id)
    lockout.clear_all(user.email)
    return user


@router.put("/users/{user_id}/role", response_model=AdminUserOut, responses={400: {}, 404: {}})
def change_role(
    user_id: uuid.UUID, body: RoleRequest, admin: AdminUser, db: DB, sessions: Sessions
) -> User:
    user = _get_user(db, user_id)
    _not_self(admin, user)
    old_role = user.role
    user.role = body.role
    record(db, admin, AuditAction.USER_ROLE_CHANGE, user, {"from": old_role, "to": body.role})
    db.commit()
    if old_role != body.role:
        sessions.revoke_all(user.id)
    return user


class BackupOut(BaseModel):
    configured: bool
    last_backup_at: datetime | None
    overdue: bool


@router.get("/backup", response_model=BackupOut)
def get_backup(admin: AdminUser) -> BackupOut:
    """Whether backups are set up (BACKUP_KEY) and when the last one was made, so the admin
    console can warn when there is none (REVIEW C1)."""
    found = backup_status(get_settings())
    return BackupOut(
        configured=found.configured, last_backup_at=found.last_backup_at, overdue=found.overdue
    )


MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"
SYSTEM_NAME = "System"


@router.get("/ai-costs", response_model=AICostsOut)
def get_ai_costs(
    admin: AdminUser,
    db: DB,
    month: Annotated[str | None, Query(pattern=MONTH_PATTERN)] = None,
) -> AICostsOut:
    """AI cost for a budget month (`YYYY-MM`, this month by default): by user, stage, provider
    and month, the average per document, and each user's budget. Read as app_admin."""
    first = (
        date.fromisoformat(f"{month}-01") if month is not None else budget.month_of(budget.now())
    )
    users = db.execute(
        select(User.id, User.display_name, User.email, User.ai_budget_aed).order_by(
            User.created_at, User.email
        )
    ).all()
    db.commit()
    costs = ai_costs(db, first)
    current = first == budget.month_of(budget.now())

    def user_out(
        user_id: uuid.UUID | None, name: str, email: str | None, budget_aed: Decimal | None
    ) -> UserCostOut:
        cost = costs.users.get(user_id)
        spent = cost.cost_aed if cost else Decimal(0)
        documents = cost.documents if cost else 0
        return UserCostOut(
            user_id=user_id,
            display_name=name,
            email=email,
            cost_aed=spent,
            calls=cost.calls if cost else 0,
            documents=documents,
            avg_per_document_aed=(
                (cost.document_cost_aed / documents).quantize(Decimal("0.000001"))
                if cost and documents
                else None
            ),
            budget_aed=budget_aed,
            budget_reached=current and budget_aed is not None and spent >= budget_aed,
            paused_documents=costs.paused.get(user_id, 0) if user_id else 0,
        )

    rows = [user_out(u.id, u.display_name, u.email, u.ai_budget_aed) for u in users]
    if None in costs.users:
        rows.append(user_out(None, SYSTEM_NAME, None, None))
    return AICostsOut(
        month=costs.month,
        cost_aed=costs.cost_aed,
        cost_usd=costs.cost_usd,
        calls=costs.calls,
        failed_calls=costs.failed_calls,
        unpriced_calls=costs.unpriced_calls,
        documents=costs.documents,
        avg_per_document_aed=costs.avg_per_document_aed,
        users=rows,
        stages=[
            StageCostOut(stage=s.key, cost_aed=s.cost_aed, calls=s.calls) for s in costs.stages
        ],
        providers=[
            ProviderCostOut(provider=s.key, model=s.model or "", cost_aed=s.cost_aed, calls=s.calls)
            for s in costs.providers
        ],
        months=[
            MonthCostOut(month=date.fromisoformat(s.key), cost_aed=s.cost_aed, calls=s.calls)
            for s in costs.months
        ],
        failures=[
            FailedCallsOut(
                stage=f.stage,
                provider=f.provider,
                model=f.model,
                status=f.status,
                http_status=f.http_status,
                error_code=f.error_code,
                calls=f.calls,
                last_at=f.last_at,
            )
            for f in costs.failures
        ],
    )


@router.put("/users/{user_id}/ai-budget", response_model=BudgetOut, responses={404: {}, 409: {}})
def set_ai_budget(user_id: uuid.UUID, body: BudgetRequest, admin: AdminUser, db: DB) -> BudgetOut:
    """Set, change or remove (null) a user's monthly AI budget. Their paused documents are
    checked at once: they go on if the user is under the new budget. A budget is refused while a
    configured model has no price (S-36.7): its calls would cost nothing and never reach it."""
    user = _get_user(db, user_id)
    unpriced = budget.unpriced_models() if body.budget_aed is not None else []
    if unpriced:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Add a price to LLM_PRICES for {', '.join(unpriced)} before setting a budget.",
        )
    old = user.ai_budget_aed
    user.ai_budget_aed = body.budget_aed
    if old != body.budget_aed:
        user.ai_budget_notified_month = None  # a budget reached again is said again
        record(
            db,
            admin,
            AuditAction.USER_AI_BUDGET,
            user,
            {
                "from": str(old) if old is not None else None,
                "to": str(body.budget_aed) if body.budget_aed is not None else None,
            },
        )
    db.commit()
    queue_resume(user.id)
    return BudgetOut(user_id=user.id, budget_aed=user.ai_budget_aed)


@router.get("/audit", response_model=list[AuditEntryOut])
def list_audit(
    admin: AdminUser, db: DB, limit: Annotated[int, Query(ge=1, le=500)] = 100
) -> list[AuditEntryOut]:
    """The most recent admin actions, newest first."""
    actor = aliased(User)
    target = aliased(User)
    rows = db.execute(
        select(AuditLog, actor, target)
        .outerjoin(actor, AuditLog.actor_id == actor.id)
        .outerjoin(target, AuditLog.target_user_id == target.id)
        .order_by(AuditLog.at.desc(), AuditLog.id)
        .limit(limit)
    ).all()
    return [
        AuditEntryOut(
            id=entry.id,
            at=entry.at,
            action=entry.action,
            actor_name=a.display_name if a else SYSTEM_ACTOR,
            actor_email=a.email if a else None,
            target_name=t.display_name if t else None,
            target_email=t.email if t else None,
            details=entry.details,
        )
        for entry, a, t in rows
    ]


@router.get("/failed-documents", response_model=list[FailedDocumentOut])
def list_failed_documents(admin: AdminUser, db: DB) -> list[FailedDocumentOut]:
    """Failed documents of every user, newest first (at most 200), without their details."""
    rows = db.execute(text("SELECT * FROM admin_failed_documents()")).mappings().all()
    return [
        FailedDocumentOut(
            document_id=r["document_id"],
            user_id=r["user_id"],
            user_name=r["user_display_name"],
            stage=r["stage"],
            error=r["error"],
            failed_at=r["failed_at"],
        )
        for r in rows
    ]


@router.post(
    "/failed-documents/{document_id}/retry",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {}},
)
def retry_failed_document(document_id: uuid.UUID, admin: AdminUser, db: DB) -> None:
    """Queue a failed document again, from the first stage."""
    owner_id = db.scalar(text("SELECT admin_requeue_failed_document(:id)"), {"id": document_id})
    if owner_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOT_FAILED)
    record(
        db,
        admin,
        AuditAction.DOCUMENT_RETRY,
        db.get(User, owner_id),
        {"document_id": str(document_id)},
    )
    db.commit()
    publish(
        {
            "user_id": str(owner_id),
            "document_id": str(document_id),
            "from_status": DocumentStatus.FAILED.value,
            "to_status": DocumentStatus.QUEUED.value,
            "at": datetime.now(UTC).isoformat(),
        }
    )
    start_pipeline(owner_id, document_id)


# --- View as (S-15.2) ---


class ViewAsRequest(BaseModel):
    user_id: uuid.UUID


class ViewedUserOut(BaseModel):
    id: uuid.UUID
    display_name: str


def _token(request: Request) -> str:
    # get_current_user has already checked that the session exists.
    return request.cookies[get_settings().session_cookie_name]


@router.post("/view-as", response_model=ViewedUserOut, responses={400: {}, 404: {}})
def start_view_as(
    body: ViewAsRequest, request: Request, admin: AdminUser, db: DB, store: ViewAsStoreDep
) -> ViewedUserOut:
    """Show this session the user's spending, read-only, until `DELETE /admin/view-as`. Not
    available while already viewing someone: exit first."""
    user = _get_user(db, body.user_id)
    _not_self(admin, user)
    record(db, admin, AuditAction.VIEW_AS_START, user)
    db.commit()
    store.start(_token(request), user.id)
    return ViewedUserOut(id=user.id, display_name=user.display_name)


@router.delete("/view-as", status_code=status.HTTP_204_NO_CONTENT)
@view_as_allowed
def end_view_as(request: Request, admin: AdminUser, db: DB, store: ViewAsStoreDep) -> None:
    """Stop viewing as a user (nothing happens when not viewing)."""
    finish(db, store, _token(request), admin)

"""The category tree (S-13.1, architecture §11).

    GET    /categories                     the tree, as a flat list (any signed-in user)
    POST   /admin/categories               add a category
    PATCH  /admin/categories/{category_id} rename it, move it, or change its purchase nature
    DELETE /admin/categories/{category_id} remove it (only when it has no sub-categories)

Categories are reference data shared by every user, not a user's data. Reads use the request's
session (every session may read `categories`); changes go through an unscoped session, the only
kind the table accepts writes from, with the audit entry in the same transaction.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record
from app.auth.deps import AdminUser, CurrentUser, UserDB
from app.models import AuditAction, Category, PurchaseNature
from app.models.category import NAME_MAX
from app.registry.admin import system_session

router = APIRouter(tags=["categories"], responses={401: {}})

NOT_FOUND = "No category with this ID."
PARENT_NOT_FOUND = "The parent category doesn't exist."
DUPLICATE = "A category with this name already exists here."
HAS_CHILDREN = "Remove or move its sub-categories first."
CYCLE = "A category can't be moved under itself or one of its sub-categories."

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=NAME_MAX)]


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    parent_id: uuid.UUID | None
    name: str
    default_purchase_nature: PurchaseNature
    position: int


class CategoryIn(BaseModel):
    parent_id: uuid.UUID | None = None
    name: Name
    default_purchase_nature: PurchaseNature


class CategoryPatch(BaseModel):
    """Only the fields sent change; `parent_id: null` moves the category to the top level."""

    parent_id: uuid.UUID | None = None
    name: Name | None = None
    default_purchase_nature: PurchaseNature | None = None


def _ordered(db: Session) -> list[Category]:
    return list(db.scalars(select(Category).order_by(Category.position, func.lower(Category.name))))


def _get(db: Session, category_id: uuid.UUID) -> Category:
    row = db.get(Category, category_id, with_for_update=True)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, NOT_FOUND)
    return row


def _check_parent(db: Session, parent_id: uuid.UUID | None, moving: uuid.UUID | None) -> None:
    """The parent exists and, when `moving` is set, isn't `moving` itself or below it."""
    seen: set[uuid.UUID] = set()
    current = parent_id
    while current is not None:
        if current == moving:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, CYCLE)
        if current in seen:  # pragma: no cover - the checks here never let a cycle in
            break
        seen.add(current)
        parent = db.get(Category, current)
        if parent is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, PARENT_NOT_FOUND)
        current = parent.parent_id


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, DUPLICATE) from None


def _snapshot(row: Category) -> dict[str, str | None]:
    return {
        "name": row.name,
        "parent_id": str(row.parent_id) if row.parent_id else None,
        "default_purchase_nature": row.default_purchase_nature,
    }


@router.get("/categories", response_model=list[CategoryOut])
def list_categories(user: CurrentUser, db: UserDB) -> list[CategoryOut]:
    return [CategoryOut.model_validate(row) for row in _ordered(db)]


@router.post(
    "/admin/categories",
    response_model=CategoryOut,
    status_code=status.HTTP_201_CREATED,
    responses={400: {}, 403: {}, 409: {}},
)
def create_category(body: CategoryIn, admin: AdminUser) -> CategoryOut:
    with system_session() as db:
        _check_parent(db, body.parent_id, None)
        last = db.scalar(
            select(func.max(Category.position)).where(
                Category.parent_id.is_(None)
                if body.parent_id is None
                else Category.parent_id == body.parent_id
            )
        )
        row = Category(
            parent_id=body.parent_id,
            name=body.name,
            default_purchase_nature=body.default_purchase_nature.value,
            position=0 if last is None else last + 1,
        )
        db.add(row)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(status.HTTP_409_CONFLICT, DUPLICATE) from None
        details = {"id": str(row.id), **_snapshot(row)}
        record(db, admin, AuditAction.CATEGORY_CREATE, details=details)
        _commit(db)
        return CategoryOut.model_validate(row)


@router.patch(
    "/admin/categories/{category_id}",
    response_model=CategoryOut,
    responses={400: {}, 403: {}, 404: {}, 409: {}},
)
def update_category(category_id: uuid.UUID, body: CategoryPatch, admin: AdminUser) -> CategoryOut:
    sent = body.model_fields_set
    with system_session() as db:
        row = _get(db, category_id)
        before = _snapshot(row)
        if "parent_id" in sent and body.parent_id != row.parent_id:
            _check_parent(db, body.parent_id, row.id)
            row.parent_id = body.parent_id
        if "name" in sent and body.name is not None:
            row.name = body.name
        if "default_purchase_nature" in sent and body.default_purchase_nature is not None:
            row.default_purchase_nature = body.default_purchase_nature.value
        after = _snapshot(row)
        if after != before:
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                raise HTTPException(status.HTTP_409_CONFLICT, DUPLICATE) from None
            record(
                db,
                admin,
                AuditAction.CATEGORY_UPDATE,
                details={"id": str(row.id), "before": before, "after": after},
            )
        _commit(db)
        db.refresh(row)
        return CategoryOut.model_validate(row)


@router.delete(
    "/admin/categories/{category_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={403: {}, 404: {}, 409: {}},
)
def delete_category(category_id: uuid.UUID, admin: AdminUser) -> None:
    with system_session() as db:
        row = _get(db, category_id)
        if db.scalar(select(Category.id).where(Category.parent_id == row.id).limit(1)):
            raise HTTPException(status.HTTP_409_CONFLICT, HAS_CHILDREN)
        details = {"id": str(row.id), **_snapshot(row)}
        record(db, admin, AuditAction.CATEGORY_DELETE, details=details)
        db.delete(row)
        db.commit()

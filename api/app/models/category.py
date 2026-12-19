"""Spending categories (S-13.1, architecture §11, §16).

`categories` is a global table (no `user_id`): one tree shared by every user. Every session may
read it; only an unscoped (system) session may write it (`app.rls.enable_system_write_only`), so
only the admin endpoints, which open a system session, can change it.

A category has a parent (`None` at the top level), a name unique among its siblings (case
ignored), and a default purchase nature: the purchase type a line item in it gets unless something
better is known (§11). `position` orders siblings.
"""

import datetime as dt
import uuid
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

NAME_MAX = 80


class PurchaseNature(StrEnum):
    DURABLE = "durable"
    CONSUMABLE = "consumable"
    DINING = "dining"
    SERVICE = "service"
    TRAVEL = "travel"
    FEE = "fee"


NATURE_VALUES = ", ".join(f"'{n.value}'" for n in PurchaseNature)


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (
        Index(
            "uq_categories_parent_name",
            "parent_id",
            func.lower(text("name")),
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(f"default_purchase_nature IN ({NATURE_VALUES})", name="purchase_nature"),
        CheckConstraint("length(btrim(name)) > 0", name="name_not_blank"),
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="not_own_parent"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    # RESTRICT: a category with sub-categories can't be removed.
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("categories.id", ondelete="RESTRICT"), index=True
    )
    name: Mapped[str] = mapped_column(String(NAME_MAX))
    default_purchase_nature: Mapped[str] = mapped_column(String(16))
    position: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class CategorySource(StrEnum):
    """How a line item's category was chosen (S-13.2), in the order they're tried."""

    OVERRIDE = "override"  # the user's own earlier choice for this description
    RULE = "rule"  # a keyword rule
    CACHE = "cache"  # an earlier AI answer for this description, any user
    AI = "ai"  # the item_category call
    USER = "user"  # the user picked it for this item


class ItemCategoryCache(Base):
    """Global: normalised description → category, from AI answers (S-13.2). Read by every
    session, written only by an unscoped one (the worker's system session)."""

    __tablename__ = "item_category_cache"
    __table_args__ = (CheckConstraint("description <> ''", name="description"),)

    description: Mapped[str] = mapped_column(String(255), primary_key=True)
    category_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("categories.id", ondelete="CASCADE"), index=True
    )
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class UserCategoryOverride(Base):
    """A user's category for a normalised description, from recategorising an item (S-13.2).
    Row-level security: each user sees only their own."""

    __tablename__ = "user_category_overrides"
    __table_args__ = (
        UniqueConstraint("user_id", "description"),
        CheckConstraint("description <> ''", name="description"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    description: Mapped[str] = mapped_column(String(255))
    category_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("categories.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

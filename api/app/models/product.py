"""Products and their names (S-19.1, architecture §11, §16).

Both tables are global (no `user_id`): every session reads them, and only an unscoped (system)
session writes them (`app.rls.enable_system_write_only`), so a user's request can't change them.
`app.products` fills them while matching line items.
"""

import datetime as dt
import uuid
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class ProductUnit(StrEnum):
    """The base unit a product is measured in; pack sizes are converted to it."""

    LITRE = "L"
    KILOGRAM = "kg"
    PIECE = "pcs"


UNIT_VALUES = ", ".join(f"'{u.value}'" for u in ProductUnit)


class MatchMethod(StrEnum):
    """How a raw name was matched to its product, in the order they're tried."""

    EXACT = "exact"  # same normalised brand and variant as a known product
    FUZZY = "fuzzy"  # near-identical to a known product (rapidfuzz)
    AI = "ai"  # the product_match call picked a known product
    NEW = "new"  # no known product: a new one was made


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("key <> ''", name="key"),
        CheckConstraint(f"unit IS NULL OR unit IN ({UNIT_VALUES})", name="unit"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    # Normalised brand and variant, without pack size or pack words: "amul taaza".
    key: Mapped[str] = mapped_column(String(255), unique=True)
    name: Mapped[str] = mapped_column(String(255))  # for display: "Amul Taaza"
    unit: Mapped[str | None] = mapped_column(String(8))
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ProductAlias(Base):
    """A normalised raw line description ("amul toned milk 1 ltr") → its product."""

    __tablename__ = "product_aliases"
    __table_args__ = (
        CheckConstraint("alias <> ''", name="alias"),
        CheckConstraint(
            "method IN (" + ", ".join(f"'{m.value}'" for m in MatchMethod) + ")", name="method"
        ),
    )

    alias: Mapped[str] = mapped_column(String(255), primary_key=True)
    product_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), index=True
    )
    method: Mapped[str] = mapped_column(String(8))
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

"""What a user did with the things they own (S-20.2, architecture §11, §16).

An asset is a line item: a durable item, or any item with a warranty (`app.assets`). These tables
hold what only the user can say about it:

- `assets`: one row per item the user marked as `sold` or `disposed`, with the date. An item with
  no row is still owned.
- `asset_photos`: photos of warranty cards or serial labels, stored as JPEG next to the invoice's
  files (`app.assets.photos`), so they go when the document is deleted.

Both rows belong to the line item. Reading the invoice again replaces its line items; the save
stage carries these rows over to the new line with the same number (`app.assets.carry`).
"""

import datetime as dt
import uuid
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class AssetStatus(StrEnum):
    OWNED = "owned"  # never stored: an item without an `assets` row
    SOLD = "sold"
    DISPOSED = "disposed"


class Asset(Base):
    __tablename__ = "assets"
    __table_args__ = (
        ForeignKeyConstraint(
            ["line_item_id", "user_id"],
            ["line_items.id", "line_items.user_id"],
            name="fk_assets_line_item_id_line_items",
            ondelete="CASCADE",
        ),
        UniqueConstraint("line_item_id", name="uq_assets_line_item_id"),
        CheckConstraint("status IN ('sold', 'disposed')", name="status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    line_item_id: Mapped[uuid.UUID] = mapped_column()
    status: Mapped[str] = mapped_column(String(16))
    status_on: Mapped[dt.date | None] = mapped_column(Date)  # when it was sold or disposed of
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class AssetPhoto(Base):
    __tablename__ = "asset_photos"
    __table_args__ = (
        ForeignKeyConstraint(
            ["line_item_id", "user_id"],
            ["line_items.id", "line_items.user_id"],
            name="fk_asset_photos_line_item_id_line_items",
            ondelete="CASCADE",
        ),
        CheckConstraint("size_bytes > 0", name="size_bytes"),
        Index("ix_asset_photos_line_item_id", "line_item_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    line_item_id: Mapped[uuid.UUID] = mapped_column()
    file_key: Mapped[str] = mapped_column(Text)  # always a JPEG
    original_filename: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

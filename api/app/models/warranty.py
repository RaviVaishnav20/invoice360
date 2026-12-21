"""Warranties of the items a user bought (S-20.1, architecture §11, §16).

One row per line item and kind: the item's own warranty (`standard`) and, when an extended
warranty was bought as a separate line, that cover (`extended`). The source always says where the
period came from: printed on the `invoice`, a category `default`, or set by the `user`.
`app.warranties` writes the invoice and default rows; user rows are never replaced by it.

The row belongs to the line item: it goes when the line item does (a line item removed in an edit,
or the invoice read again, which replaces its line items).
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


class WarrantySource(StrEnum):
    INVOICE = "invoice"  # the period is printed on the invoice
    DEFAULT = "default"  # not printed: the category default (`WARRANTY_DEFAULT_MONTHS`)
    USER = "user"  # entered or changed by the user


class WarrantyKind(StrEnum):
    STANDARD = "standard"  # the item's own warranty, from the manufacturer or seller
    EXTENDED = "extended"  # an extended warranty or protection plan bought as its own line


def _values(enum: type[StrEnum]) -> str:
    return ", ".join(f"'{member.value}'" for member in enum)


class Warranty(Base):
    __tablename__ = "warranties"
    __table_args__ = (
        ForeignKeyConstraint(
            ["line_item_id", "user_id"],
            ["line_items.id", "line_items.user_id"],
            name="fk_warranties_line_item_id_line_items",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["invoice_id", "user_id"],
            ["invoices.id", "invoices.user_id"],
            name="fk_warranties_invoice_id_invoices",
            ondelete="CASCADE",
        ),
        UniqueConstraint("line_item_id", "kind", name="uq_warranties_line_item_id_kind"),
        CheckConstraint(f"kind IN ({_values(WarrantyKind)})", name="kind"),
        CheckConstraint(f"source IN ({_values(WarrantySource)})", name="source"),
        CheckConstraint("period_months > 0", name="period_months"),
        CheckConstraint("ends_on > starts_on", name="dates"),
        Index("ix_warranties_invoice_id", "invoice_id"),
        Index("ix_warranties_user_id_ends_on", "user_id", "ends_on"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    invoice_id: Mapped[uuid.UUID] = mapped_column()
    # The item covered. For an extended warranty, the item it was bought for (not its own line).
    line_item_id: Mapped[uuid.UUID] = mapped_column()
    kind: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(16))
    period_months: Mapped[int] = mapped_column(Integer)
    starts_on: Mapped[dt.date] = mapped_column(Date)
    ends_on: Mapped[dt.date] = mapped_column(Date)  # the start plus the period
    provider: Mapped[str | None] = mapped_column(Text)
    serial_no: Mapped[str | None] = mapped_column(Text)  # serial number or IMEI, as printed
    return_by: Mapped[dt.date | None] = mapped_column(Date)  # last day to return the item
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

"""Merchants, invoices, their line items and user corrections (S-7.3, architecture §16).

`merchants` is global: one row per normalised name and country, shared by every user, found or
created when an invoice is saved. The other three tables are user-owned with row-level security.

An invoice belongs to exactly one document (`document_id` is unique), and line items and
corrections reference their invoice by `(invoice_id, user_id)`, so a row can never point at
another user's invoice. Saving a document again updates its invoice in place and replaces its line
items (`app.pipeline.save`), so corrections keep their invoice.

Base-layer fields have their own columns; category fields and type extras go in `extras` (JSONB).
Amounts are NUMERIC(14,2); quantities and unit prices may carry 4 decimals.
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.category import NATURE_VALUES
from app.models.product import UNIT_VALUES

MONEY = Numeric(14, 2)
FINE = Numeric(16, 4)  # quantities and unit prices (a price per kg, a weight)
FX_RATE = Numeric(24, 12)

REVIEW_UNREVIEWED = "unreviewed"
REVIEW_REVIEWED = "reviewed"
# The kind of a refund or credit note: money back, stored negative (S-22.2).
REFUND = "refund"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )


def _user_fk() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("users.id", ondelete="CASCADE"))


def _created_at() -> Mapped[dt.datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class Merchant(Base):
    """A shop or platform, shared by all users. `normalised_name` + `country` identify it
    (`app.pipeline.save.normalise_merchant_name`); `name` is the first printed form seen."""

    __tablename__ = "merchants"
    __table_args__ = (
        # NULLS NOT DISTINCT: one row per name when the country is unknown, too.
        UniqueConstraint(
            "normalised_name",
            "country",
            name="uq_merchants_normalised_name_country",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("normalised_name <> ''", name="normalised_name"),
        CheckConstraint("country ~ '^[A-Z]{2}$'", name="country"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(255))
    normalised_name: Mapped[str] = mapped_column(String(255))
    platform: Mapped[str | None] = mapped_column(String(100))
    country: Mapped[str | None] = mapped_column(String(2))
    tax_id: Mapped[str | None] = mapped_column(String(64))
    aliases: Mapped[list[str]] = mapped_column(
        ARRAY(String(255)), default=list, server_default="{}"
    )
    # Created by `make seed-demo` (S-14.1). Cleared as soon as a real invoice uses the merchant
    # (`find_or_create_merchant`), so `make clear-demo` deletes only merchants no real data uses.
    is_demo: Mapped[bool] = mapped_column(default=False, server_default="false")
    created_at: Mapped[dt.datetime] = _created_at()


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_invoices_id_user_id"),
        UniqueConstraint("document_id", name="uq_invoices_document_id"),
        ForeignKeyConstraint(
            ["document_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_invoices_document_id_documents",
            ondelete="CASCADE",
        ),
        # Deleting the account clears only this column, never `user_id` (migration 0079).
        ForeignKeyConstraint(
            ["paid_account_id", "user_id"],
            ["accounts.id", "accounts.user_id"],
            name="fk_invoices_paid_account_id_accounts",
            ondelete="SET NULL (paid_account_id)",
        ),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency"),
        CheckConstraint("country ~ '^[A-Z]{2}$'", name="country"),
        CheckConstraint("card_last4 ~ '^[0-9]{4}$'", name="card_last4"),
        CheckConstraint("review_status IN ('unreviewed', 'reviewed')", name="review_status"),
        CheckConstraint("paid_by_type IN ('card', 'bank', 'wallet')", name="paid_by_type"),
        Index("ix_invoices_user_id_date", "user_id", "date"),
        Index("ix_invoices_merchant_id", "merchant_id"),
        Index("ix_invoices_type_version_id", "type_version_id"),
        Index("ix_invoices_user_id_grand_total_aed", "user_id", "grand_total_aed"),
        Index("ix_invoices_linked_invoice_id", "linked_invoice_id"),
        Index("ix_invoices_user_id_order_no", "user_id", "order_no"),
        Index("ix_invoices_booking_refs", "booking_refs", postgresql_using="gin"),
        Index("ix_invoices_paid_account_id", "paid_account_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    document_id: Mapped[uuid.UUID] = mapped_column()
    merchant_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("merchants.id", ondelete="SET NULL")
    )
    # The type version that extracted it (S-10.1); None when no registry version matched.
    type_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoice_type_versions.id", ondelete="SET NULL")
    )
    doc_kind: Mapped[str | None] = mapped_column(String(32))
    invoice_no: Mapped[str | None] = mapped_column(Text)
    order_no: Mapped[str | None] = mapped_column(Text)
    # Every booking reference and PNR printed (travel category fields), as `normalise_ref` writes
    # them; documents sharing one are the same booking (S-22.2, `app.documents.bookings`).
    booking_refs: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default=text("'{}'::text[]")
    )
    date: Mapped[dt.date | None] = mapped_column(Date)
    country: Mapped[str | None] = mapped_column(String(2))
    currency: Mapped[str | None] = mapped_column(String(3))
    subtotal: Mapped[Decimal | None] = mapped_column(MONEY)
    tax_total: Mapped[Decimal | None] = mapped_column(MONEY)
    discount: Mapped[Decimal | None] = mapped_column(MONEY)
    shipping: Mapped[Decimal | None] = mapped_column(MONEY)
    grand_total: Mapped[Decimal | None] = mapped_column(MONEY)
    # AED per 1 unit of `currency` on the invoice date, and the total in AED (S-12.2,
    # `app.fx.convert`). None when there is no total, no currency or no rate yet.
    fx_rate: Mapped[Decimal | None] = mapped_column(FX_RATE)
    grand_total_aed: Mapped[Decimal | None] = mapped_column(MONEY)
    payment_method: Mapped[str | None] = mapped_column(String(32))
    card_last4: Mapped[str | None] = mapped_column(String(4))
    # The type of the account whose transaction paid it (S-28.3): card, bank or wallet, from its
    # oldest paying link; null when none. Kept by `app.matching.paid_with.refresh_payment_types`,
    # so the admin's view shows how it was paid without reading accounts or transactions (§13).
    paid_by_type: Mapped[str | None] = mapped_column(String(8))
    # The account or card the user says paid it (S-34.9, "Paid with"), for an invoice no statement
    # row is linked to yet: "Paid from" counts it there, and matching looks only in that account.
    paid_account_id: Mapped[uuid.UUID | None] = mapped_column()
    # Category fields and type extras: {"category": …, "category_fields": {…}, "type_fields": {…}}.
    extras: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    # The extraction answer this invoice was saved from. Document content: never log it.
    raw_extraction: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # The validators' results (`app.validation`, S-7.4): checks run and failures per field path.
    validation: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Read with the generic fallback, not a type of its own (§5.4).
    provisional: Mapped[bool] = mapped_column(default=True, server_default="true")
    # `reviewed` once a user has saved the invoice from its detail page (S-8.2).
    review_status: Mapped[str] = mapped_column(
        String(16), default=REVIEW_UNREVIEWED, server_default=REVIEW_UNREVIEWED
    )
    reviewed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    # Whether it counts in spending (S-18.1): false for an order screenshot once the real invoice
    # of its order arrived, or a payment proof linked to the invoice it paid (S-18.2), which
    # `linked_invoice_id` then points at (`app.documents.screenshots`, `app.documents.payments`).
    counts_in_totals: Mapped[bool] = mapped_column(default=True, server_default="true")
    # The invoice this one is linked to; kept null if that invoice is deleted.
    linked_invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoices.id", ondelete="SET NULL")
    )
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class LineItem(Base):
    __tablename__ = "line_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["invoice_id", "user_id"],
            ["invoices.id", "invoices.user_id"],
            name="fk_line_items_invoice_id_invoices",
            ondelete="CASCADE",
        ),
        UniqueConstraint("invoice_id", "line_no", name="uq_line_items_invoice_id_line_no"),
        UniqueConstraint("id", "user_id", name="uq_line_items_id_user_id"),
        CheckConstraint("line_no >= 1", name="line_no"),
        CheckConstraint("tax_rate >= 0 AND tax_rate <= 100", name="tax_rate"),
        CheckConstraint("hsn_code ~ '^[0-9]{4,8}$'", name="hsn_code"),
        CheckConstraint(
            "category_source IS NULL OR category_source IN "
            "('override', 'rule', 'cache', 'ai', 'user')",
            name="category_source",
        ),
        CheckConstraint(
            f"purchase_nature IS NULL OR purchase_nature IN ({NATURE_VALUES})",
            name="purchase_nature",
        ),
        CheckConstraint(f"pack_unit IS NULL OR pack_unit IN ({UNIT_VALUES})", name="pack_unit"),
        CheckConstraint("pack_size IS NULL OR pack_size > 0", name="pack_size"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    invoice_id: Mapped[uuid.UUID] = mapped_column()
    line_no: Mapped[int] = mapped_column(Integer)  # printed order, from 1
    description_raw: Mapped[str] = mapped_column(Text)
    qty: Mapped[Decimal | None] = mapped_column(FINE)
    unit: Mapped[str | None] = mapped_column(Text)
    unit_price: Mapped[Decimal | None] = mapped_column(FINE)
    line_total: Mapped[Decimal | None] = mapped_column(MONEY)
    tax_rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    tax_amount: Mapped[Decimal | None] = mapped_column(MONEY)
    hsn_code: Mapped[str | None] = mapped_column(String(8))  # India: 4 to 8 digits
    # The item's spending category and how it was chosen (S-13.2, `app.categorise`).
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL"), index=True
    )
    category_source: Mapped[str | None] = mapped_column(String(16))
    # durable, consumable… from the category and an AED threshold (S-13.3, `categorise.nature`).
    purchase_nature: Mapped[str | None] = mapped_column(String(16))
    # The item's product, and the size of one unit bought in a base unit (S-19.1,
    # `app.products`): "Amul Taaza 1L" → 1 L, "6 x 200ml" → 1.2 L.
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("products.id", ondelete="SET NULL"), index=True
    )
    pack_size: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    pack_unit: Mapped[str | None] = mapped_column(String(8))
    # For an extended warranty bought as its own line: the item it covers, on the same invoice
    # (S-20.1, `app.warranties`).
    parent_line_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("line_items.id", ondelete="SET NULL")
    )
    # Category line fields (grocery `weighed`, pharmacy `batch_no`…) and type line extras.
    extras: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[dt.datetime] = _created_at()


class Correction(Base):
    """A user's change to one extracted field (written by invoice editing, S-8.2)."""

    __tablename__ = "corrections"
    __table_args__ = (
        ForeignKeyConstraint(
            ["invoice_id", "user_id"],
            ["invoices.id", "invoices.user_id"],
            name="fk_corrections_invoice_id_invoices",
            ondelete="CASCADE",
        ),
        CheckConstraint("field_path <> ''", name="field_path"),
        Index("ix_corrections_invoice_id_at", "invoice_id", "at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    invoice_id: Mapped[uuid.UUID] = mapped_column()
    field_path: Mapped[str] = mapped_column(String(255))  # e.g. `grand_total`, `line_items/2/qty`
    old_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    new_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

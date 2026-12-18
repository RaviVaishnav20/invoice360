"""The canonical part of an extracted invoice: the base-layer fields (S-7.1, architecture §5.1).

Extraction output is first validated against the composed JSON schema; this model then turns
the base fields into Python types: amounts become `Decimal` (never float), dates become `date`.
Category fields and type extras are kept as plain dicts; dashboards read only base and category
fields, and extras are stored as JSONB.
"""

import datetime as dt
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

PaymentMethod = Literal["card", "cash", "upi", "cod", "wallet", "bank_transfer", "other"]


def _no_float(value: Any) -> Any:
    """Amounts arrive as strings ("12.50"); a float would already have lost precision."""
    if isinstance(value, float):
        raise ValueError("amounts must be decimal strings, not floats")
    return value


Amount = Annotated[Decimal, BeforeValidator(_no_float), Field(max_digits=14, decimal_places=2)]
# Unit prices and quantities may carry up to 4 decimals (e.g. a price per kg, a weight).
Fine = Annotated[Decimal, BeforeValidator(_no_float), Field(max_digits=16, decimal_places=4)]
Rate = Annotated[Decimal, BeforeValidator(_no_float), Field(ge=0, le=100, decimal_places=2)]


class LineItem(BaseModel):
    """One printed line. Line fields from a category layer (e.g. grocery `weighed`) are kept as
    extra attributes (`model_extra`)."""

    model_config = ConfigDict(extra="allow", frozen=True)

    description: str
    qty: Fine | None = None
    unit: str | None = None
    unit_price: Fine | None = None
    line_total: Amount | None = None
    tax_rate: Rate | None = None
    tax_amount: Amount | None = None
    # Type-layer line fields, e.g. `hsn_code`.
    extras: dict[str, Any] = Field(default_factory=dict)


class InvoiceExtraction(BaseModel):
    """Base fields of one invoice or receipt, as printed. None means not printed."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    merchant: str | None = None
    invoice_no: str | None = None
    order_no: str | None = None
    date: dt.date | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    subtotal: Amount | None = None
    tax_total: Amount | None = None
    discount: Amount | None = None
    shipping: Amount | None = None
    grand_total: Amount | None = None
    payment_method: PaymentMethod | None = None
    card_last4: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    line_items: list[LineItem] = Field(default_factory=list)
    category_fields: dict[str, Any] = Field(default_factory=dict)
    extras: dict[str, Any] = Field(default_factory=dict)

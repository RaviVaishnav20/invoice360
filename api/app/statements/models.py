"""One statement page as read by the AI, in Python types (S-25.2, architecture §9.3).

The answer is first validated against the composed JSON schema (statement layers plus the page
layer); this model then turns it into real dates and `Decimal` amounts that fit NUMERIC(14,2). A
page that doesn't load gets one repair call (`app.statements.extract`).

A debit or credit of zero counts as not printed. A row with both a debit and a credit is refused,
since it can't be told which way the money went.
"""

import datetime as dt
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.extraction.models import Amount


class StatementRow(BaseModel):
    """One printed row, or the part of it visible on its page. Any field may be None."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    date: dt.date | None = None
    posting_date: dt.date | None = None
    description: str | None = None
    debit: Amount | None = Field(default=None, ge=0)
    credit: Amount | None = Field(default=None, ge=0)
    balance: Amount | None = None
    reference: str | None = Field(default=None, max_length=100)

    @field_validator("debit", "credit")
    @classmethod
    def _zero_is_none(cls, value: Decimal | None) -> Decimal | None:
        return None if value is not None and value == 0 else value

    @field_validator("description", "reference")
    @classmethod
    def _one_line(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return " ".join(value.split()) or None

    @model_validator(mode="after")
    def _one_direction(self) -> "StatementRow":
        if self.debit is not None and self.credit is not None:
            raise ValueError("a row has a debit or a credit, not both")
        return self


class PageTotals(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    brought_forward: Amount | None = None
    carried_forward: Amount | None = None
    total_debits: Amount | None = Field(default=None, ge=0)
    total_credits: Amount | None = Field(default=None, ge=0)

    def printed(self) -> bool:
        return any(v is not None for v in self.model_dump().values())


class AccountFields(BaseModel):
    """The account-type fields with a column of their own; any other field (holder name, branch,
    instalment plans) is kept as it is."""

    model_config = ConfigDict(extra="allow", frozen=True)

    statement_date: dt.date | None = None
    due_date: dt.date | None = None
    previous_balance: Amount | None = None
    total_due: Amount | None = None
    minimum_due: Amount | None = None
    credit_limit: Amount | None = None
    purchases: Amount | None = None
    payments: Amount | None = None
    fees_and_interest: Amount | None = None
    total_debits: Amount | None = None
    total_credits: Amount | None = None


class StatementPage(BaseModel):
    """What one page gave: the header fields it prints, its rows and its printed totals."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    bank: str | None = None
    account_last4: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    account_type: str | None = None
    period_start: dt.date | None = None
    period_end: dt.date | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    opening_balance: Amount | None = None
    closing_balance: Amount | None = None
    transactions: list[StatementRow] = Field(default_factory=list)
    account_fields: AccountFields = Field(default_factory=AccountFields)
    extras: dict[str, Any] = Field(default_factory=dict)
    page_totals: PageTotals = Field(default_factory=PageTotals)

    @field_validator("account_fields", mode="before")
    @classmethod
    def _null_fields(cls, value: Any) -> Any:
        return {} if value is None else value

    @field_validator("page_totals", mode="before")
    @classmethod
    def _null_totals(cls, value: Any) -> Any:
        return {} if value is None else value

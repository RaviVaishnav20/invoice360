"""Reading and editing a contract (S-21.4, architecture §11).

`apply_edit` takes the whole form, compares it with the saved row, and for every value that
changed writes a `contract_corrections` row (field name, old, new), as invoice editing does with
`corrections` (S-8.2). Then it works out what follows from the terms again:

- a changed provider finds or creates its merchant (`app.pipeline.save`), so the contract moves to
  that merchant's subscription;
- a changed fee, currency or start date converts the fee to AED again;
- an end date the user typed is kept as printed. An end date left as it was, while it was worked
  out, is worked out again from the start date and the term; an empty one too.

Saving the same form twice writes no new corrections. The contract is marked reviewed.

Values are document content: never log them, only field names.
"""

import datetime as dt
import logging
import uuid
from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.contracts.terms import FeePeriod, Service, term_end
from app.fx.convert import to_aed
from app.models import Contract, ContractCorrection, Document, DocumentStatus
from app.pipeline.save import country_of, find_or_create_merchant

log = logging.getLogger(__name__)

# A contract can be edited once the pipeline has finished with its document.
EDITABLE: frozenset[str] = frozenset({DocumentStatus.PROCESSED.value})

Money = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]

# Fields copied straight from the form to their column, in form order.
FIELDS = (
    "provider",
    "service",
    "plan",
    "fee",
    "currency",
    "fee_period",
    "start_date",
    "min_term_months",
    "end_date",
    "notice_days",
    "auto_renews",
    "early_termination_fee",
    "account_last4",
)


class NotEditable(Exception):
    """The contract's document is being processed again."""


def _blank_to_none(value: Any) -> Any:
    if isinstance(value, str) and not value.strip():
        return None
    return value


class ContractEdit(BaseModel):
    """The contract form: every term."""

    model_config = ConfigDict(extra="forbid")

    provider: Text | None = None
    service: Service | None = None
    plan: Text | None = None
    fee: Money | None = None
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Za-z]{3}$")] | None = None
    fee_period: FeePeriod | None = None
    start_date: dt.date | None = None
    min_term_months: Annotated[int, Field(ge=0, le=120)] | None = None
    end_date: dt.date | None = None
    notice_days: Annotated[int, Field(ge=0, le=365)] | None = None
    auto_renews: bool | None = None
    early_termination_fee: Money | None = None
    account_last4: Annotated[str, StringConstraints(pattern=r"^[0-9]{4}$")] | None = None

    _blank = field_validator(*FIELDS, mode="before")(_blank_to_none)

    @field_validator("currency")
    @classmethod
    def _upper(cls, value: str | None) -> str | None:
        return value.upper() if value is not None else None


def get_contract(db: Session, user_id: uuid.UUID, contract_id: uuid.UUID) -> Contract | None:
    return db.scalar(
        select(Contract).where(Contract.id == contract_id, Contract.user_id == user_id)
    )


def document_status(db: Session, contract: Contract) -> str:
    status: str = db.scalars(
        select(Document.status).where(
            Document.id == contract.document_id, Document.user_id == contract.user_id
        )
    ).one()
    return status


def _json(value: Any) -> Any:
    """A value as stored in a correction: dates and amounts as strings."""
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    return value


def _same(old: Any, new: Any) -> bool:
    if isinstance(old, Decimal) and isinstance(new, Decimal):
        return old.compare(new) == 0
    return bool(old == new)


def apply_edit(db: Session, contract: Contract, edit: ContractEdit) -> int:
    """Save the form on the contract; returns how many corrections were written. The caller
    commits. Raises `NotEditable`."""
    if document_status(db, contract) not in EDITABLE:
        raise NotEditable
    old = {name: getattr(contract, name) for name in FIELDS}
    new = edit.model_dump()
    changed = [name for name in FIELDS if not _same(old[name], new[name])]
    for name in changed:
        db.add(
            ContractCorrection(
                user_id=contract.user_id,
                contract_id=contract.id,
                field_path=name,
                old_value=_json(old[name]),
                new_value=_json(new[name]),
            )
        )
        setattr(contract, name, new[name])

    if "provider" in changed:
        document = db.get(Document, contract.document_id)
        triage = (document.triage or {}) if document is not None else {}
        country = country_of(triage, contract.currency)
        contract.merchant_id = (
            find_or_create_merchant(db, contract.provider, country, None)
            if contract.provider
            else None
        )
    if {"fee", "currency", "start_date"} & set(changed):
        on = contract.start_date or contract.created_at.astimezone(dt.UTC).date()
        aed = to_aed(db, contract.fee, contract.currency, on)
        contract.fx_rate, contract.fee_aed = aed.fx_rate, aed.grand_total_aed
    if "end_date" in changed and contract.end_date is not None:
        contract.end_date_estimated = False  # typed by the user
    elif contract.end_date is None or contract.end_date_estimated:
        contract.end_date, contract.end_date_estimated = term_end(
            None, contract.start_date, contract.min_term_months
        )
    contract.reviewed_at = func.now()
    db.flush()
    log.info(
        "contract %s: saved, %d field(s) corrected (%s)",
        contract.id,
        len(changed),
        ", ".join(changed) or "none",
    )
    return len(changed)

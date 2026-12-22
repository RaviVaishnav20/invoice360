"""A bank's spreadsheet layout, and reading a statement's rows with it (S-25.4, architecture §9.3).

The first CSV or Excel file of a layout is mapped by one AI call (`app.statements.columns`): which
column holds the date, the description, the amounts and the balance, how dates are written, and how
a debit is told from a credit. That `Layout` is saved on the statement type version it resolved to,
in `invoice_type_versions.column_mapping`:

    {"layouts": [<Layout as JSON>, ...]}

one entry per header fingerprint (`app.statements.tabular.fingerprint`), so a generic type keeps
the layouts of every bank that resolves to it. A later file whose header has a saved fingerprint is
read by `read_rows` alone: no AI call. A layout holds column numbers, header names, formats and
markers: never a value from a file.

Amounts are read in one of three ways:

- **two columns** (`debit` and `credit`): the column a value is in gives its direction; a minus in
  either is ignored;
- **one signed column** (`amount`): a negative value is a debit, or a credit when
  `negative_means` says so (a card's export where charges are positive); `(120.00)` and `120.00-`
  are negative too;
- **one column and a marker** (`amount` and `marker`): the marker cell (`Dr`, `CR`, ...; it may be
  the amount's own cell, "120.00 Dr") gives the direction.

A balance marked with the other direction is negative: "Dr" on a bank account (overdrawn), "Cr" on
a card (paid in more than owed).

Rows after the header become transactions: a row without an amount is skipped (an opening balance
line, a blank), and the table ends at the first blank row after a transaction (totals often follow
it). A row without an amount but with a balance, before the first transaction, is the opening
balance ("Balance brought forward"): the first row's balance is checked from it. When the rows
run newest first, it is the closing balance instead. A row whose
amount, date or balance doesn't read with the layout raises `LayoutMismatch`, with
the row number and the field, never the value: the file isn't laid out as the layout says.
"""

import datetime as dt
import logging
import re
import uuid
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.extraction.statement_schema import CREDIT_CARD
from app.models import AccountType, InvoiceType, InvoiceTypeVersion, TypeFamily, TypeStatus
from app.statements.models import StatementPage, StatementRow
from app.statements.tabular import Cell, Row, cell_text, fingerprint, header_candidates

log = logging.getLogger(__name__)

MAX_LAYOUTS = 50  # per type version; the oldest goes first
MAX_MARKERS = 10

# strftime directives a layout's date format may use, and the ones it must.
_DATE_DIRECTIVES = frozenset("dmyYbBjHIMSpaAf")
_DIRECTIVE = re.compile(r"%(.)")
_NUMBER = re.compile(r"^[0-9]+(\.[0-9]+)?$")
_LETTERS = re.compile(r"[A-Za-z]+")
_WORDS = re.compile(r"[A-Za-z]+\.?")  # a word and its full stop ("CR.")
_DIGITS = re.compile(r"[0-9]")
_CENT = Decimal("0.01")


class LayoutMismatch(Exception):
    """The table doesn't read with the layout. The message names a row and a field, never a
    value from the file."""


def _marker(text: str) -> str:
    return text.strip().strip(".").lower()


class Layout(BaseModel):
    """How one bank lays out its CSV or Excel statement. Column numbers count from 0 within the
    header row."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    header: list[str] = Field(max_length=60)  # normalised header names
    bank: str | None = Field(default=None, max_length=100)
    country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    account_type: str | None = None  # an `AccountType` value
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    date: int = Field(ge=0)
    posting_date: int | None = Field(default=None, ge=0)
    description: list[int] = Field(min_length=1, max_length=5)
    reference: int | None = Field(default=None, ge=0)
    debit: int | None = Field(default=None, ge=0)
    credit: int | None = Field(default=None, ge=0)
    amount: int | None = Field(default=None, ge=0)
    marker: int | None = Field(default=None, ge=0)
    balance: int | None = Field(default=None, ge=0)
    date_format: str = Field(min_length=2, max_length=40)
    negative_means: Literal["debit", "credit"] = "debit"
    debit_markers: list[str] = Field(default_factory=list, max_length=MAX_MARKERS)
    credit_markers: list[str] = Field(default_factory=list, max_length=MAX_MARKERS)
    last4_column: int | None = Field(default=None, ge=0)
    last4_label: str | None = Field(default=None, max_length=60)
    prompt_version: str | None = None
    saved_at: dt.datetime | None = None

    @field_validator("account_type")
    @classmethod
    def _account_type(cls, value: str | None) -> str | None:
        return value if value in {t.value for t in AccountType} else None

    @field_validator("debit_markers", "credit_markers")
    @classmethod
    def _markers(cls, values: list[str]) -> list[str]:
        cleaned = [_marker(v) for v in values]
        return [m for m in dict.fromkeys(cleaned) if m and len(m) <= 10 and m.isalpha()]

    @field_validator("last4_label")
    @classmethod
    def _label(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = " ".join(value.split())
        if not value or _DIGITS.search(value):  # a label, never a number
            return None
        return value

    @field_validator("date_format")
    @classmethod
    def _date_format(cls, value: str) -> str:
        directives = set(_DIRECTIVE.findall(value.replace("%%", "")))
        if not directives <= _DATE_DIRECTIVES:
            raise ValueError("the date format uses an unknown directive")
        if not {"d", "j"} & directives or not {"y", "Y"} & directives:
            raise ValueError("the date format needs a day and a year")
        if not {"m", "b", "B", "j"} & directives:
            raise ValueError("the date format needs a month")
        return value

    @model_validator(mode="after")
    def _columns(self) -> "Layout":
        width = len(self.header)
        used = [
            self.date,
            self.posting_date,
            *self.description,
            self.reference,
            self.debit,
            self.credit,
            self.amount,
            self.marker,
            self.balance,
            self.last4_column,
        ]
        if any(c is not None and c >= width for c in used):
            raise ValueError("a column is past the header's last column")
        two = self.debit is not None and self.credit is not None
        if two == (self.amount is not None):
            raise ValueError("amounts are either a debit and a credit column, or one amount column")
        if self.marker is not None and not (self.debit_markers or self.credit_markers):
            raise ValueError("a marker column needs its debit or credit markers")
        return self

    @property
    def is_card(self) -> bool:
        return self.account_type == AccountType.CREDIT_CARD.value

    def as_json(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


@dataclass(frozen=True)
class ReadTable:
    """A statement's rows, read with its layout, as one page; how many rows were skipped."""

    page: StatementPage
    skipped: int
    last4: str | None


def _at(row: Row, column: int | None) -> Cell:
    if column is None or column >= len(row):
        return None
    return row[column]


def parse_amount(cell: Cell) -> tuple[Decimal, list[str]] | None:
    """A cell as an amount and the words around it (markers such as "Dr"); None when empty.
    `(120.00)`, `-120.00` and `120.00-` are negative. Raises ValueError when it isn't a number."""
    if cell is None:
        return None
    if isinstance(cell, Decimal):
        return cell.quantize(_CENT, rounding=ROUND_HALF_UP), []
    if isinstance(cell, dt.date):
        raise ValueError("a date, not an amount")
    words = [_marker(w) for w in _LETTERS.findall(cell)]
    text = _WORDS.sub("", cell)
    text = re.sub(r"[\s,'\u00a0]|[^\x00-\x7f]", "", text)  # spaces, separators, symbols (₹, د.إ)
    if not text.strip("-"):  # empty, or a dash standing for nothing
        if words:
            raise ValueError("no number")
        return None
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative, text = True, text[1:-1]
    if text.startswith("+"):
        text = text[1:]
    if text.startswith("-"):
        negative, text = not negative, text[1:]
    elif text.endswith("-"):
        negative, text = not negative, text[:-1]
    if not _NUMBER.match(text):
        raise ValueError("not a number")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError("not a number") from None
    if value != value.quantize(_CENT):
        raise ValueError("more than two decimals")
    value = value.quantize(_CENT)
    return (-value if negative else value), words


def parse_date(cell: Cell, date_format: str) -> dt.date | None:
    """A cell as a date; None when empty. Raises ValueError when it doesn't read."""
    if cell is None:
        return None
    if isinstance(cell, dt.date):
        return cell
    if isinstance(cell, Decimal):
        raise ValueError("a number, not a date")
    return dt.datetime.strptime(cell, date_format).date()


def _direction(layout: Layout, row: Row) -> tuple[Decimal, bool] | None:
    """The row's amount (not negative) and whether it is a debit; None when it has none."""
    if layout.amount is None:
        debit = parse_amount(_at(row, layout.debit))
        credit = parse_amount(_at(row, layout.credit))
        if debit is not None and debit[0] == 0:
            debit = None
        if credit is not None and credit[0] == 0:
            credit = None
        if debit is not None and credit is not None:
            raise ValueError("both a debit and a credit")
        if debit is not None:
            return abs(debit[0]), True
        if credit is not None:
            return abs(credit[0]), False
        return None
    found = parse_amount(_at(row, layout.amount))
    if found is None or found[0] == 0:
        return None
    value, words = found
    if layout.marker is not None:
        if layout.marker != layout.amount:
            words = [_marker(w) for w in _LETTERS.findall(cell_text(_at(row, layout.marker)))]
        if any(w in layout.debit_markers for w in words):
            return abs(value), True
        if any(w in layout.credit_markers for w in words):
            return abs(value), False
        raise ValueError("no debit or credit marker")
    negative = value < 0
    is_debit = negative if layout.negative_means == "debit" else not negative
    return abs(value), is_debit


def _balance(layout: Layout, row: Row) -> Decimal | None:
    found = parse_amount(_at(row, layout.balance))
    if found is None:
        return None
    value, words = found
    # The other side of zero: overdrawn on an account, in credit on a card.
    other = layout.credit_markers if layout.is_card else layout.debit_markers
    if value > 0 and any(w in other for w in words):
        value = -value
    return value


def _description(layout: Layout, row: Row) -> str | None:
    parts = [cell_text(_at(row, c)) for c in layout.description]
    text = " ".join(p for p in parts if p)
    return text or None


def _text(cell: Cell, limit: int) -> str | None:
    text = cell_text(cell)[:limit].strip()
    return text or None


def _last4(text: str) -> str | None:
    digits = "".join(_DIGITS.findall(text))
    return digits[-4:] if len(digits) >= 4 else None


def find_last4(layout: Layout, table: list[Row], header_index: int) -> str | None:
    """The account's last 4 digits: from its column on the first row that has one, or from the
    lines above the header, after the layout's label ("Account number: 1234567890" or the label
    in one cell and the number in the next)."""
    if layout.last4_column is not None:
        for row in table[header_index + 1 :]:
            found = _last4(cell_text(_at(row, layout.last4_column)))
            if found is not None:
                return found
    if layout.last4_label is None:
        return None
    label = layout.last4_label.lower()
    for row in table[:header_index]:
        for index, cell in enumerate(row):
            text = cell_text(cell)
            at = text.lower().find(label)
            if at < 0:
                continue
            found = _last4(text[at + len(label) :])
            if found is None:
                rest = [cell_text(c) for c in row[index + 1 :] if c is not None]
                found = _last4(rest[0]) if rest else None
            if found is not None:
                return found
    return None


def read_rows(layout: Layout, table: list[Row], header_index: int) -> ReadTable:
    """The statement in `table`, its header row at `header_index`, read with `layout`. Raises
    `LayoutMismatch`."""
    rows: list[StatementRow] = []
    skipped = 0
    opening: Decimal | None = None
    for number, row in enumerate(table[header_index + 1 :], start=header_index + 2):
        if not any(c is not None for c in row):
            if rows:
                break  # the table ended; totals or notes may follow
            continue
        try:
            found = _direction(layout, row)
        except ValueError:
            raise LayoutMismatch(f"row {number}: amount") from None
        if found is None:
            skipped += 1
            if not rows:
                try:
                    opening = _balance(layout, row)
                except ValueError:
                    raise LayoutMismatch(f"row {number}: balance") from None
            continue
        amount, is_debit = found
        try:
            date = parse_date(_at(row, layout.date), layout.date_format)
            posting = parse_date(_at(row, layout.posting_date), layout.date_format)
        except ValueError:
            raise LayoutMismatch(f"row {number}: date") from None
        try:
            balance = _balance(layout, row)
        except ValueError:
            raise LayoutMismatch(f"row {number}: balance") from None
        try:
            rows.append(
                StatementRow(
                    date=date,
                    posting_date=posting,
                    description=_description(layout, row),
                    debit=amount if is_debit else None,
                    credit=None if is_debit else amount,
                    balance=balance,
                    reference=_text(_at(row, layout.reference), 100),
                )
            )
        except ValidationError:
            raise LayoutMismatch(f"row {number}: amount") from None
    if not rows:
        raise LayoutMismatch("no rows")
    if all(r.date is None for r in rows):
        raise LayoutMismatch("no dates")
    dates = [r.date for r in rows if r.date is not None]
    closing: Decimal | None = None
    if len(dates) > 1 and dates[0] > dates[-1]:  # newest first: the line above is the latest
        opening, closing = None, opening
    last4 = find_last4(layout, table, header_index)
    page = StatementPage(
        bank=layout.bank,
        account_last4=last4,
        account_type=CREDIT_CARD if layout.is_card else None,
        period_start=min(dates),
        period_end=max(dates),
        currency=layout.currency,
        opening_balance=opening,
        closing_balance=closing,
        transactions=rows,
    )
    return ReadTable(page=page, skipped=skipped, last4=last4)


# --- Saved layouts ---


@dataclass(frozen=True)
class KnownLayout:
    layout: Layout
    header_index: int
    version_id: uuid.UUID


def _saved(version: InvoiceTypeVersion) -> list[dict[str, Any]]:
    mapping = version.column_mapping or {}
    layouts = mapping.get("layouts") if isinstance(mapping, dict) else None
    return [entry for entry in layouts or [] if isinstance(entry, dict)]


def _statement_versions(db: Session) -> list[InvoiceTypeVersion]:
    """The active versions of enabled statement types that have saved layouts."""
    return list(
        db.scalars(
            select(InvoiceTypeVersion)
            .join(InvoiceType, InvoiceType.id == InvoiceTypeVersion.type_id)
            .where(
                InvoiceType.family == TypeFamily.STATEMENT.value,
                InvoiceType.status == TypeStatus.ACTIVE.value,
                InvoiceTypeVersion.is_active,
                InvoiceTypeVersion.column_mapping.is_not(None),
            )
            .order_by(InvoiceType.key)
        )
    )


def find_known_layout(db: Session, table: list[Row]) -> KnownLayout | None:
    """The saved layout whose header is one of the table's first rows, or None."""
    saved: dict[str, tuple[dict[str, Any], uuid.UUID]] = {}
    for version in _statement_versions(db):
        for entry in _saved(version):
            print_ = entry.get("fingerprint")
            if isinstance(print_, str):
                saved.setdefault(print_, (entry, version.id))
    if not saved:
        return None
    for index in header_candidates(table):
        found = saved.get(fingerprint(table[index]))
        if found is None:
            continue
        entry, version_id = found
        try:
            layout = Layout.model_validate(entry)
        except ValidationError:
            log.warning("layout: a saved layout on version %s doesn't load; ignored", version_id)
            continue
        return KnownLayout(layout, index, version_id)
    return None


def save_layout(db: Session, version_id: uuid.UUID, layout: Layout) -> None:
    """Save `layout` on type version `version_id`, replacing any saved layout with its
    fingerprint on any version (one that no longer reads the bank's files). `db` must be a system
    session (`app.registry.admin.system_session`); the caller commits."""
    entry = layout.model_copy(update={"saved_at": dt.datetime.now(dt.UTC)}).as_json()
    versions = list(
        db.scalars(
            select(InvoiceTypeVersion)
            .where(
                (InvoiceTypeVersion.id == version_id)
                | InvoiceTypeVersion.column_mapping.is_not(None)
            )
            .order_by(InvoiceTypeVersion.id)
            # NO KEY UPDATE: the statement the caller's own transaction is saving holds a key
            # share lock on its version row (a foreign key), which FOR UPDATE would wait on.
            .with_for_update(key_share=True)  # FOR NO KEY UPDATE
        )
    )
    for version in versions:
        kept = [e for e in _saved(version) if e.get("fingerprint") != layout.fingerprint]
        if version.id == version_id:
            kept = [*kept, entry][-MAX_LAYOUTS:]
        elif len(kept) == len(_saved(version)):
            continue
        version.column_mapping = {**(version.column_mapping or {}), "layouts": kept}
    db.flush()

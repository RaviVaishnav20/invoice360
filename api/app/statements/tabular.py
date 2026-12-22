"""Read a CSV or Excel statement into a table of cells (S-25.4, architecture §9.3).

A bank's download is a table: maybe a few lines about the account first (the bank's name, the
account number, the period), then a header row, then one row per transaction, maybe totals after.
`read_table` turns the file into rows of cells, each a stripped string, a `Decimal` (an Excel
number), a `date` (an Excel date) or None (empty). Nothing here knows which column is which: that is
the layout's job (`app.statements.layout`).

- **CSV:** decoded as UTF-8 (with or without a BOM), UTF-16 with a BOM, or Windows-1252, and split
  with the delimiter its first lines agree on (`app.documents.filetypes.csv_dialect`).
- **XLSX:** the first sheet with a table on it, read with openpyxl in read-only mode, values as
  last calculated by Excel. openpyxl parses the XML through defusedxml (a dependency for that
  reason), and the workbook is refused when it would unpack to more than `MAX_UNPACKED_BYTES`.
- At most `MAX_ROWS` rows and `MAX_COLUMNS` columns are kept; more than that is refused, not cut.

The header row is told by `header_candidates`: one of the first `HEADER_SCAN_ROWS` rows with at
least three cells, all of them words (`is_header`). Its cells, normalised (`normalise_header`),
give the table's `fingerprint`, which finds the saved layout of the next file from the same bank.
A cell with four digits in a row can't be a header (it is an account number or a date), so no such
value ever becomes part of a fingerprint or a saved layout.

Pure functions: nothing here reads or writes the database.
"""

import csv
import datetime as dt
import hashlib
import io
import re
import zipfile
from collections.abc import Iterator
from decimal import Decimal, InvalidOperation

from app.documents.filetypes import CSV, CSV_MIN_COLUMNS, CSV_MIN_ROWS, XLSX, csv_dialect
from app.documents.filetypes import decode_text as _decode

Cell = str | Decimal | dt.date | None
Row = list[Cell]

MAX_ROWS = 20_000
MAX_COLUMNS = 60
MAX_CELL_CHARS = 1_000
MAX_UNPACKED_BYTES = 100 * 1024 * 1024
HEADER_SCAN_ROWS = 30
MAX_HEADER_CHARS = 60

_HEADER_JUNK = re.compile(r"[^0-9a-z%]+")
_FOUR_DIGITS = re.compile(r"[0-9]{4}")
_LETTER = re.compile(r"[^\W\d_]")
_DIGIT = re.compile(r"[0-9]")


class TableUnreadable(Exception):
    """The file can't be read as a table. `code` names why; never any of the file's content."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _cell(value: object) -> Cell:
    """One cell as a `Cell`: text stripped (empty is None), numbers as `Decimal`, dates as dates."""
    if value is None:
        return None
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        try:
            # Excel keeps numbers as doubles: 120.5 may come back as 120.49999999999999.
            return Decimal(repr(round(value, 6))).normalize()
        except InvalidOperation:
            return None
    text = " ".join(str(value).split())[:MAX_CELL_CHARS]
    return text or None


def _trimmed(row: Row) -> Row:
    end = len(row)
    while end and row[end - 1] is None:
        end -= 1
    return row[:end]


def _checked(rows: Iterator[Row]) -> list[Row]:
    table: list[Row] = []
    for row in rows:
        row = _trimmed(row)
        if len(row) > MAX_COLUMNS:
            raise TableUnreadable("too_many_columns")
        table.append(row)
        if len(table) > MAX_ROWS:
            raise TableUnreadable("too_many_rows")
    while table and not table[-1]:
        table.pop()
    if sum(1 for row in table if len(row) >= CSV_MIN_COLUMNS) < CSV_MIN_ROWS:
        raise TableUnreadable("no_table")
    return table


def read_csv(data: bytes) -> list[Row]:
    text = _decode(data, final=True)
    if text is None:
        raise TableUnreadable("not_text")
    delimiter = csv_dialect(text[: 64 * 1024])
    if delimiter is None:
        raise TableUnreadable("no_table")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        return _checked([_cell(value) for value in row] for row in reader)
    except csv.Error:
        raise TableUnreadable("bad_csv") from None


def _unpacked_size(data: bytes) -> int:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return sum(info.file_size for info in archive.infolist())
    except (zipfile.BadZipFile, OSError, EOFError, ValueError):
        raise TableUnreadable("bad_xlsx") from None


def read_xlsx(data: bytes) -> list[Row]:
    if _unpacked_size(data) > MAX_UNPACKED_BYTES:
        raise TableUnreadable("too_large")
    import openpyxl  # loaded only for workbooks

    try:
        workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:  # noqa: BLE001 - any parser error: the message may quote the file
        raise TableUnreadable("bad_xlsx") from None
    try:
        sheets = [workbook.active, *workbook.worksheets] if workbook.active else workbook.worksheets
        seen: set[int] = set()
        for sheet in sheets:
            if sheet is None or id(sheet) in seen:
                continue
            seen.add(id(sheet))
            try:
                return _checked(
                    [_cell(value) for value in row] for row in sheet.iter_rows(values_only=True)
                )
            except TableUnreadable as exc:
                if exc.code != "no_table":
                    raise
            except Exception:  # noqa: BLE001 - as above
                raise TableUnreadable("bad_xlsx") from None
    finally:
        workbook.close()
    raise TableUnreadable("no_table")


def read_table(data: bytes, mime: str) -> list[Row]:
    """The file's rows. Raises `TableUnreadable`."""
    if mime == CSV.mime:
        return read_csv(data)
    if mime == XLSX.mime:
        return read_xlsx(data)
    raise TableUnreadable("not_a_table")


def cell_text(cell: Cell) -> str:
    """A cell as text, for the model and for markers: dates as ISO dates."""
    if cell is None:
        return ""
    if isinstance(cell, dt.date):
        return cell.isoformat()
    if isinstance(cell, Decimal):
        return format(cell, "f")
    return cell


def normalise_header(cell: Cell) -> str:
    """A header cell compared loosely: lower case, letters and digits only ("Debit (AED)" →
    "debit aed")."""
    return _HEADER_JUNK.sub(" ", cell_text(cell).lower()).strip()


def is_header(row: Row) -> bool:
    """A row that can be a table's header: at least three cells, all short text, none holding four
    digits in a row (an account number or a date) or digits without a letter (an amount). A
    symbol such as "#" is a header."""
    cells = [c for c in row if c is not None]
    texts = [c for c in cells if isinstance(c, str)]
    return (
        len(cells) >= CSV_MIN_COLUMNS
        and len(texts) == len(cells)
        and sum(1 for c in texts if _LETTER.search(c)) >= CSV_MIN_COLUMNS - 1
        and all(len(c) <= MAX_HEADER_CHARS and not _FOUR_DIGITS.search(c) for c in texts)
        and not any(_DIGIT.search(c) and not _LETTER.search(c) for c in texts)
    )


def header_candidates(table: list[Row]) -> Iterator[int]:
    """The indexes of the rows that may be the header, first first."""
    for index, row in enumerate(table[:HEADER_SCAN_ROWS]):
        if is_header(row):
            yield index


def header_names(row: Row) -> list[str]:
    return [normalise_header(c) for c in row]


def fingerprint(row: Row) -> str:
    """What identifies a bank's layout: its normalised header cells, hashed."""
    joined = "|".join(header_names(row))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()

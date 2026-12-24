"""Write an export's sheets as an XLSX workbook or a ZIP of CSV files (S-33.4).

Text in the data comes from documents and statements, so it must never run as a formula: every
text cell in the workbook is stored as text (openpyxl would read `=…` as a formula otherwise), and
a CSV field starting with `=`, `+`, `-`, `@`, a tab or a carriage return gets a leading `'`, so
Excel shows it as typed. Amounts stay numbers, with two decimals.
"""

import csv
import datetime as dt
import io
import zipfile
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import Cell as XlsxCell
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet._write_only import WriteOnlyWorksheet

from app.export.sheets import Cell, Sheet

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ZIP_MEDIA_TYPE = "application/zip"

_NUMBER_FORMATS = {
    "money": "#,##0.00",
    "rate": "0.######",
    "date": "yyyy-mm-dd",
    "month": "mmm yyyy",
}
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_BOLD = Font(bold=True)


def _cell(sheet: WriteOnlyWorksheet, value: Cell, number_format: str | None) -> XlsxCell:
    # openpyxl writes a Decimal exactly and a date as a date; its type hints leave both out.
    raw: Any = value
    cell = WriteOnlyCell(sheet, raw)
    if isinstance(value, str):
        cell.data_type = "s"  # text, even when it starts with "="
        return cell
    if number_format and isinstance(value, (Decimal, int, dt.date)):
        cell.number_format = _NUMBER_FORMATS[number_format]
    return cell


def to_xlsx(sheets: Sequence[Sheet]) -> bytes:
    """One worksheet per sheet, a bold header row frozen at the top."""
    book = Workbook(write_only=True)
    for sheet in sheets:
        ws = book.create_sheet(sheet.name)
        ws.freeze_panes = "A2"
        for index, name in enumerate(sheet.columns, start=1):
            ws.column_dimensions[get_column_letter(index)].width = max(12, len(name) + 2)
        header = []
        for name in sheet.columns:
            cell = WriteOnlyCell(ws, name)
            cell.data_type = "s"
            cell.font = _BOLD
            header.append(cell)
        ws.append(header)
        for row in sheet.rows:
            ws.append(
                [_cell(ws, value, fmt) for value, fmt in zip(row, sheet.formats, strict=True)]
            )
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _csv_field(value: Cell) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return f"'{value}" if value.startswith(_FORMULA_START) else value
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")  # never in exponent form
    return str(value)


def to_csv(sheet: Sheet) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(sheet.columns)
    for row in sheet.rows:
        writer.writerow([_csv_field(value) for value in row])
    return out.getvalue()


def csv_name(sheet: Sheet) -> str:
    return sheet.name.lower().replace(" ", "-") + ".csv"


def to_zip(sheets: Sequence[Sheet]) -> bytes:
    """One CSV file per sheet, UTF-8 with a byte order mark so Excel reads the text right."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for sheet in sheets:
            archive.writestr(csv_name(sheet), "\ufeff" + to_csv(sheet))
    return buffer.getvalue()

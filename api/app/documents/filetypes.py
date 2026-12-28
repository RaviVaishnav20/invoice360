"""Which uploads are accepted, judged by their content rather than their name (S-3.1, S-25.4,
S-34.32, §15).

Accepted: JPEG, PNG, WebP, HEIC/HEIF and PDF, told by their first bytes, and the spreadsheets
banks let you download (S-25.4): Excel workbooks (`.xlsx`, a ZIP holding `xl/workbook.xml`) and
CSV (text that splits into the same number of columns on its first lines). Plain text (S-34.32) has
nothing in its bytes that says what it is, so it is the one type that also needs its name: a file
called `.txt` that holds readable text with a number in it, not a line or two of notes. A `.docx`
renamed to `.pdf` is still rejected, and a JPEG named `.png` is stored as the JPEG it is.
"""

import codecs
import csv
import io
import re
import zipfile
from dataclasses import dataclass
from typing import IO

# Enough for every signature below.
SNIFF_BYTES = 32
# How much of a text file is looked at to tell whether it is a CSV.
CSV_SNIFF_BYTES = 64 * 1024
CSV_DELIMITERS = ",;\t|"
# The first lines of a CSV must split alike: at least this many rows of this many columns.
CSV_MIN_ROWS = 3
CSV_MIN_COLUMNS = 3
# A text file with less than this (letters and digits, no spaces) is a note, not a bill.
TEXT_MIN_CHARS = 40
TEXT_SUFFIX = ".txt"

CSV_ENCODINGS = ("utf-8-sig", "utf-16", "cp1252")

ZIP_MAGIC = b"PK\x03\x04"
XLSX_WORKBOOK = "xl/workbook.xml"

# ISO base media "ftyp" brands used by HEIC/HEIF still images.
_HEIF_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1", b"heif"}


@dataclass(frozen=True)
class FileType:
    ext: str
    mime: str


JPEG = FileType("jpg", "image/jpeg")
PNG = FileType("png", "image/png")
WEBP = FileType("webp", "image/webp")
HEIC = FileType("heic", "image/heic")
PDF = FileType("pdf", "application/pdf")
CSV = FileType("csv", "text/csv")
XLSX = FileType("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
TEXT = FileType("txt", "text/plain")

# Spreadsheets: read as tables by code, never rendered as pages (S-25.4).
TABLE_MIMES = frozenset({CSV.mime, XLSX.mime})

ALLOWED_DESCRIPTION = "jpg, png, webp, heic, pdf, txt, csv or xlsx"


def sniff(head: bytes) -> FileType | None:
    """The image or PDF type `head` (the file's first bytes) starts like, or None."""
    if head.startswith(b"\xff\xd8\xff"):
        return JPEG
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return WEBP
    if head[4:8] == b"ftyp" and head[8:12] in _HEIF_BRANDS:
        return HEIC
    # PDF readers accept the header anywhere in the first KiB; real-world files put it first.
    if head.startswith(b"%PDF-"):
        return PDF
    return None


def decode_text(data: bytes, *, final: bool = False) -> str | None:
    """`data` as text, in the first encoding that reads it; None for binary data. With
    `final=False`, `data` is the start of a file, and a character cut at its end is left out."""
    utf16 = data.startswith((b"\xff\xfe", b"\xfe\xff"))
    if b"\x00" in data and not utf16:
        return None
    for encoding in CSV_ENCODINGS:
        if (encoding == "utf-16") != utf16:
            continue
        try:
            return codecs.getincrementaldecoder(encoding)().decode(data, final=final)
        except UnicodeDecodeError:
            continue
    return None


def csv_dialect(text: str) -> str | None:
    """The delimiter `text` (a CSV's first part) is split with, or None when it isn't a CSV: its
    first non-blank lines must give at least `CSV_MIN_ROWS` rows of the same width, at least
    `CSV_MIN_COLUMNS` wide. A banner line before the table (a bank's name) is allowed."""
    lines = text.splitlines()
    if len(text) >= CSV_SNIFF_BYTES - 4:  # cut mid-line: leave the last line out
        lines = lines[:-1]
    sample = "\n".join(line for line in lines if line.strip())
    best: tuple[int, str] | None = None
    for delimiter in CSV_DELIMITERS:
        try:
            rows = list(csv.reader(io.StringIO(sample), delimiter=delimiter))
        except csv.Error:
            continue
        widths = [len(r) for r in rows if len(r) >= CSV_MIN_COLUMNS]
        if not widths:
            continue
        common = max(set(widths), key=widths.count)
        if widths.count(common) >= CSV_MIN_ROWS and (best is None or common > best[0]):
            best = (common, delimiter)
    return best[1] if best else None


_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0e-\x1f]")


def is_text_bill(text: str) -> bool:
    """`text` could be a bill: readable, long enough, and with a number in it."""
    if _CONTROL_CHARS.search(text):
        return False
    characters = "".join(text.split())
    return len(characters) >= TEXT_MIN_CHARS and any(c.isdigit() for c in characters)


def is_xlsx(stream: IO[bytes]) -> bool:
    """True when `stream` (at its start; left there) is an Excel workbook."""
    try:
        with zipfile.ZipFile(stream) as archive:
            return XLSX_WORKBOOK in archive.namelist()
    except (zipfile.BadZipFile, OSError, EOFError, ValueError):
        return False
    finally:
        stream.seek(0)


def detect(stream: IO[bytes], name: str = "") -> FileType | None:
    """The accepted type of the file in `stream` (seekable, at its start; left there), or None.
    `name` matters only for plain text, accepted when it is called `.txt`."""
    head = stream.read(CSV_SNIFF_BYTES)
    stream.seek(0)
    found = sniff(head[:SNIFF_BYTES])
    if found is not None:
        return found
    if head.startswith(ZIP_MAGIC):
        return XLSX if is_xlsx(stream) else None
    text = decode_text(head)
    if text is not None and csv_dialect(text) is not None:
        return CSV
    if text is not None and name.lower().endswith(TEXT_SUFFIX) and is_text_bill(text):
        return TEXT
    return None

"""Opening an uploaded ZIP safely (S-17.1, architecture §7, §15).

A ZIP is recognised by its content: it starts like a ZIP, has a readable central directory, and is
not an office document or other format that is a ZIP inside (`.docx`, `.xlsx`, `.odt`, `.epub`,
`.jar`), which stay "not a supported file type".

Before anything is unpacked, the whole listing is checked, and the ZIP is refused as a whole when:

- an entry's path is unsafe: absolute, a drive letter, or with a `..` segment ("ZIP slip"), or the
  entry is a symlink;
- an entry is password protected;
- it holds more than `MAX_ENTRIES` files, or they unpack to more than `MAX_TOTAL_BYTES`;
- an entry unpacks to more than `MAX_RATIO` times its packed size (a "ZIP bomb").

Entry names are never used as paths: each entry is stored under the app's own storage keys like any
other upload (`app.documents.keys`), so even an unsafe name could not write outside them. Refusing
the ZIP is a second layer, and tells the user something is wrong with it.

Folders and system clutter (`__MACOSX/`, hidden files, `Thumbs.db`, `desktop.ini`) are dropped
without a word. Everything else is unpacked one entry at a time; the caller checks each entry's
type and size like a single upload, and lists the ones it skips.

`zipfile` stops reading an entry at its declared size and checks its CRC, so an entry can't unpack
to more than the listing says; a mismatch raises one of `UNREADABLE`.
"""

import re
import stat
import zipfile
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import BinaryIO

# The most the web app passes through in one request (web/next.config.ts), less form overhead.
MAX_ARCHIVE_BYTES = 99 * 1024 * 1024
MAX_ENTRIES = 200
MAX_TOTAL_BYTES = 500 * 1024 * 1024
MAX_RATIO = 100
# Small entries may compress very well (a text file, a blank image) without being a bomb.
RATIO_FLOOR_BYTES = 1024 * 1024

ZIP_MAGIC = b"PK\x03\x04"

# Files at the root of formats that are ZIPs inside but aren't archives of files.
_CONTAINER_MARKERS = frozenset({"[Content_Types].xml", "mimetype", "META-INF/MANIFEST.MF"})
_JUNK_NAMES = frozenset({"thumbs.db", "desktop.ini"})
_DRIVE = re.compile(r"^[A-Za-z]:")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

# Raised while reading a damaged entry: a bad CRC, a truncated stream, an unknown compression.
UNREADABLE: tuple[type[Exception], ...] = (
    zipfile.BadZipFile,
    zlib.error,
    EOFError,
    NotImplementedError,
)

UNSAFE_PATHS = "This ZIP has unsafe file paths, so it wasn't opened."
ENCRYPTED = "This ZIP is password protected. Upload the files without a password."
TOO_MANY_ENTRIES = f"This ZIP has more than {MAX_ENTRIES} files. Split it into smaller ZIPs."
TOO_BIG_UNPACKED = (
    f"This ZIP unpacks to more than {MAX_TOTAL_BYTES // (1024 * 1024)} MB. "
    "Split it into smaller ZIPs."
)
SUSPICIOUS_RATIO = "This ZIP looks unsafe (a file in it unpacks to far more than its size)."
ARCHIVE_TOO_LARGE = f"Larger than {MAX_ARCHIVE_BYTES // (1024 * 1024)} MB."
EMPTY = "This ZIP has no files in it."
NESTED = "A ZIP inside a ZIP isn't opened. Upload it on its own."
UNREADABLE_ENTRY = "Couldn't be read from the ZIP."


class RefusedZip(Exception):
    """The ZIP is refused as a whole; the message is shown to the user."""


@dataclass(frozen=True)
class Entry:
    """A file to unpack: `path` is its cleaned path inside the ZIP, for display only."""

    path: str
    info: zipfile.ZipInfo


def _size(stream: BinaryIO) -> int:
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(0)
    return size


def is_zip(stream: BinaryIO) -> bool:
    """Whether `stream` (seekable, at its start) is a ZIP of files to unpack."""
    head = stream.read(len(ZIP_MAGIC))
    stream.seek(0)
    if head != ZIP_MAGIC:
        return False
    try:
        if not zipfile.is_zipfile(stream):
            return False
        with zipfile.ZipFile(stream) as archive:
            names = set(archive.namelist())
    except (zipfile.BadZipFile, OSError, ValueError):
        return False
    finally:
        stream.seek(0)
    return names.isdisjoint(_CONTAINER_MARKERS)


def _segments(name: str) -> list[str]:
    return [s for s in name.replace("\\", "/").split("/") if s not in ("", ".")]


def _is_unsafe(info: zipfile.ZipInfo) -> bool:
    name = info.filename.replace("\\", "/")
    if name.startswith("/") or _DRIVE.match(name):
        return True
    if ".." in name.split("/"):
        return True
    mode = info.external_attr >> 16
    return stat.S_ISLNK(mode)


def _is_junk(segments: list[str]) -> bool:
    if not segments or segments[0] == "__MACOSX":
        return True
    return any(s.startswith(".") for s in segments) or segments[-1].lower() in _JUNK_NAMES


def display_path(info: zipfile.ZipInfo) -> str:
    """The entry's path inside the ZIP, cleaned for display: `/` separators, no control
    characters, at most 255 characters (the end is kept)."""
    path = _CONTROL.sub("", "/".join(_segments(info.filename))).strip()
    return path[-255:] or "file"


def plan(archive: zipfile.ZipFile) -> list[Entry]:
    """The entries to unpack, in archive order. Raises `RefusedZip` when the ZIP is unsafe or
    over a limit, or has nothing to unpack."""
    infos = archive.infolist()
    # Unsafe paths refuse the ZIP even when they'd be dropped as clutter.
    if any(_is_unsafe(info) for info in infos):
        raise RefusedZip(UNSAFE_PATHS)
    entries: list[Entry] = []
    total = 0
    for info in infos:
        if info.is_dir() or _is_junk(_segments(info.filename)):
            continue
        if info.flag_bits & 0x1:
            raise RefusedZip(ENCRYPTED)
        if info.file_size > RATIO_FLOOR_BYTES and info.file_size > MAX_RATIO * max(
            info.compress_size, 1
        ):
            raise RefusedZip(SUSPICIOUS_RATIO)
        total += info.file_size
        entries.append(Entry(display_path(info), info))
    if len(entries) > MAX_ENTRIES:
        raise RefusedZip(TOO_MANY_ENTRIES)
    if total > MAX_TOTAL_BYTES:
        raise RefusedZip(TOO_BIG_UNPACKED)
    if not entries:
        raise RefusedZip(EMPTY)
    return entries


@contextmanager
def open_zip(stream: BinaryIO) -> Iterator[tuple[zipfile.ZipFile, list[Entry]]]:
    """Open the ZIP in `stream` (seekable) and check it (`plan`). Raises `RefusedZip`."""
    if _size(stream) > MAX_ARCHIVE_BYTES:
        raise RefusedZip(ARCHIVE_TOO_LARGE)
    try:
        archive = zipfile.ZipFile(stream)
    except (zipfile.BadZipFile, OSError, ValueError):
        raise RefusedZip(UNREADABLE_ENTRY) from None
    with archive:
        yield archive, plan(archive)

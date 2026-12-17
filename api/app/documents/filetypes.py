"""Which uploads are accepted, judged by their first bytes rather than their name (S-3.1, §15).

Accepted: JPEG, PNG, WebP, HEIC/HEIF and PDF. A `.docx` renamed to `.pdf` is still rejected, and a
JPEG named `.png` is stored as the JPEG it is.
"""

from dataclasses import dataclass

# Enough for every signature below.
SNIFF_BYTES = 32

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

ALLOWED_DESCRIPTION = "jpg, png, webp, heic or pdf"


def sniff(head: bytes) -> FileType | None:
    """The accepted type `head` (the file's first bytes) starts like, or None."""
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

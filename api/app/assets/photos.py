"""Photos of warranty cards and serial labels (S-20.2).

Each photo is opened with Pillow (JPEG, PNG, WebP or HEIC; the bytes decide, not the name), turned
upright, shrunk to at most `MAX_EDGE` pixels on its long edge and saved as a JPEG. Saving it again
drops its metadata, so a phone photo's location never reaches storage.

Files live next to the invoice's own files:

    {user_id}/{document_id}/assets/{photo_id}.jpg

so deleting the document deletes them too.
"""

import io
import logging
import uuid
from typing import BinaryIO

import pillow_heif
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.assets.service import AssetRow, get_asset
from app.documents.keys import document_prefix
from app.documents.service import clean_filename
from app.models import AssetPhoto
from app.storage import Storage

log = logging.getLogger(__name__)

pillow_heif.register_heif_opener()

MAX_BYTES = 25 * 1024 * 1024
MAX_PIXELS = 60_000_000  # a 60 MP photo; larger is refused before it is decoded
MAX_EDGE = 2560
MAX_PHOTOS = 10
QUALITY = 85
FORMATS = {"JPEG", "PNG", "WEBP", "HEIF", "MPO"}

NOT_AN_IMAGE = "Not a photo we can open. Use JPEG, PNG, WebP or HEIC."
TOO_LARGE = f"Larger than {MAX_BYTES // (1024 * 1024)} MB."
TOO_MANY = f"An item can have up to {MAX_PHOTOS} photos."


class BadPhoto(ValueError):
    """The upload can't be stored; the message says why, for the user."""


class PhotoNotFound(LookupError):
    pass


def photo_key(user_id: uuid.UUID, document_id: uuid.UUID, photo_id: uuid.UUID) -> str:
    return f"{document_prefix(user_id, document_id)}/assets/{photo_id}.jpg"


def to_jpeg(stream: BinaryIO) -> tuple[bytes, int, int]:
    """The photo as an upright JPEG without metadata, and its width and height."""
    data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise BadPhoto(TOO_LARGE)
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in FORMATS:
                raise BadPhoto(NOT_AN_IMAGE)
            if image.width * image.height > MAX_PIXELS:
                raise BadPhoto(TOO_LARGE)
            upright = ImageOps.exif_transpose(image)
            upright.thumbnail((MAX_EDGE, MAX_EDGE))
            rgb = upright.convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError) as exc:
        if isinstance(exc, BadPhoto):
            raise
        raise BadPhoto(NOT_AN_IMAGE) from None
    out = io.BytesIO()
    rgb.save(out, "JPEG", quality=QUALITY, optimize=True)
    return out.getvalue(), rgb.width, rgb.height


def add_photo(
    db: Session,
    storage: Storage,
    user_id: uuid.UUID,
    line_id: uuid.UUID,
    filename: str | None,
    stream: BinaryIO,
) -> AssetRow:
    """Store a photo for the item. The caller commits; if it fails, the file is left behind
    without a row, under the document's folder."""
    row = get_asset(db, user_id, line_id)
    stored = db.scalar(
        select(func.count())
        .select_from(AssetPhoto)
        .where(AssetPhoto.user_id == user_id, AssetPhoto.line_item_id == line_id)
    )
    if (stored or 0) >= MAX_PHOTOS:
        raise BadPhoto(TOO_MANY)
    jpeg, width, height = to_jpeg(stream)
    photo_id = uuid.uuid4()
    key = photo_key(user_id, row.document.id, photo_id)
    saved = storage.save(key, io.BytesIO(jpeg))
    db.add(
        AssetPhoto(
            id=photo_id,
            user_id=user_id,
            line_item_id=line_id,
            file_key=key,
            original_filename=clean_filename(filename),
            size_bytes=saved.size,
            width=width,
            height=height,
        )
    )
    db.flush()
    log.info("assets: photo %s stored for line %s", photo_id, line_id)
    return get_asset(db, user_id, line_id)


def get_photo(
    db: Session, user_id: uuid.UUID, line_id: uuid.UUID, photo_id: uuid.UUID
) -> AssetPhoto:
    get_asset(db, user_id, line_id)
    photo = db.scalar(
        select(AssetPhoto).where(
            AssetPhoto.id == photo_id,
            AssetPhoto.user_id == user_id,
            AssetPhoto.line_item_id == line_id,
        )
    )
    if photo is None:
        raise PhotoNotFound(photo_id)
    return photo


def remove_photo(db: Session, user_id: uuid.UUID, line_id: uuid.UUID, photo_id: uuid.UUID) -> str:
    """Delete the photo's row; returns its file's key. The row goes in the caller's commit: delete
    the file (`delete_file`) after that commit, so a failed commit never loses it."""
    photo = get_photo(db, user_id, line_id, photo_id)
    key = photo.file_key
    db.delete(photo)
    db.flush()
    return key


def delete_file(storage: Storage, key: str) -> None:
    try:
        storage.delete_prefix(key)
    except OSError:
        log.warning("assets: could not delete photo file %s", key)

"""Storage keys of a document's files (S-3.1, S-5.2; see `app.storage`).

{user_id}/{document_id}/original.{ext}       a single uploaded file, as uploaded
{user_id}/{document_id}/originals/{NNN}.{ext} the files of a combined upload, as uploaded
{user_id}/{document_id}/pages/{NNN}.{ext}     processed page images (preprocessing)
{user_id}/{document_id}/replaced/{token}.{ext} a file uploaded to replace the document's file or
                                              one of its pages (S-6.3); a new token each time,
                                              so the old file is kept until the change commits
"""

import uuid


def document_prefix(user_id: uuid.UUID, document_id: uuid.UUID) -> str:
    return f"{user_id}/{document_id}"


def original_key(user_id: uuid.UUID, document_id: uuid.UUID, ext: str) -> str:
    return f"{document_prefix(user_id, document_id)}/original.{ext}"


def page_key(user_id: uuid.UUID, document_id: uuid.UUID, page_no: int, ext: str) -> str:
    """A processed page image (written by preprocessing)."""
    return f"{document_prefix(user_id, document_id)}/pages/{page_no:03d}.{ext}"


def part_key(user_id: uuid.UUID, document_id: uuid.UUID, part_no: int, ext: str) -> str:
    """One uploaded file of a combined document, as uploaded."""
    return f"{document_prefix(user_id, document_id)}/originals/{part_no:03d}.{ext}"


def replacement_key(user_id: uuid.UUID, document_id: uuid.UUID, ext: str) -> str:
    """A new, unique key for a file that replaces the document's file or one of its pages."""
    return f"{document_prefix(user_id, document_id)}/replaced/{uuid.uuid4().hex}.{ext}"

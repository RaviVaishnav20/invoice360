"""A document's pages as an AI request: images in page order plus the PDF text layer (§4.1, §14).

Shared by the triage (S-6.2) and extract (S-7.2) stages. Each stage sets its own text caps: a
classification needs a glimpse, extraction needs every line item.
"""

from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.llm.base import ImageInput, ImageMediaType, LLMConfigError
from app.models import Document, DocumentPage
from app.pipeline.preprocess import DIGITAL
from app.storage import Storage

_IMAGE_TYPES: frozenset[str] = frozenset({"image/jpeg", "image/png", "image/gif", "image/webp"})
_TEXT_END = "</document_text>"


def load_pages(db: Session, document: Document) -> list[DocumentPage]:
    """The document's pages in page order; `LLMConfigError` if it has none."""
    pages = list(
        db.scalars(
            select(DocumentPage)
            .where(DocumentPage.document_id == document.id)
            .order_by(DocumentPage.page_no)
        )
    )
    if not pages:
        raise LLMConfigError("document has no pages to send")
    return pages


def page_images(pages: list[DocumentPage], storage: Storage) -> list[ImageInput]:
    """Every page's processed image, in the order given."""
    images: list[ImageInput] = []
    for page in pages:
        if page.mime not in _IMAGE_TYPES:
            raise LLMConfigError(f"page {page.page_no} is {page.mime}, not an image a model reads")
        with storage.open(page.file_key) as handle:
            images.append(ImageInput(handle.read(), cast(ImageMediaType, page.mime)))
    return images


def document_text(
    pages: list[DocumentPage], template: str, *, page_limit: int, total_limit: int
) -> str | None:
    """The text layer of the digital PDF pages, capped, in the prompt's wrapper; None if none."""
    parts: list[str] = []
    budget = total_limit
    for page in pages:
        if page.pdf_kind != DIGITAL or not page.text or budget <= 0:
            continue
        # The closing tag can't appear inside, so the text can't end the data block early.
        text = page.text.replace(_TEXT_END, "")[: min(page_limit, budget)].strip()
        budget -= len(text)
        parts.append(f'<page number="{page.page_no}">\n{text}\n</page>')
    if not parts:
        return None
    return template.replace("{pages}", "\n".join(parts))

"""A document's pages as an AI request: images in page order plus the PDF text layer (§4.1, §14).

Shared by the triage (S-6.2) and extract (S-7.2) stages. Each stage sets its own text caps: a
classification needs a glimpse, extraction needs every line item. Extraction also labels each
image (S-7.5): "Part i of n" for photos or tiles that may overlap, "Page i of n" for PDF pages.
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


def page_images(
    pages: list[DocumentPage], storage: Storage, labels: list[str] | None = None
) -> list[ImageInput]:
    """Every page's processed image, in the order given, each with its label when given."""
    if labels is not None and len(labels) != len(pages):
        raise ValueError("one label per page")
    images: list[ImageInput] = []
    for i, page in enumerate(pages):
        if page.mime not in _IMAGE_TYPES:
            raise LLMConfigError(f"page {page.page_no} is {page.mime}, not an image a model reads")
        with storage.open(page.file_key) as handle:
            label = labels[i] if labels is not None else None
            images.append(ImageInput(handle.read(), cast(ImageMediaType, page.mime), label))
    return images


def are_parts(pages: list[DocumentPage]) -> bool:
    """True when the pages are parts of one picture that may overlap: several photos combined
    into one document (S-7.5), or the tiles of a tall image. PDF pages never overlap."""
    return len(pages) > 1 and all(page.pdf_kind is None for page in pages)


def page_labels(pages: list[DocumentPage], part_template: str, page_template: str) -> list[str]:
    """One label per page from the prompt's templates ({number}, {count}): the part template
    when the pages may overlap, else the page template."""
    template = part_template if are_parts(pages) else page_template
    count = str(len(pages))
    return [
        template.replace("{number}", str(number)).replace("{count}", count)
        for number in range(1, len(pages) + 1)
    ]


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

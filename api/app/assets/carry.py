"""Keep what the user said about their items when an invoice is read again (S-20.2).

Reading an invoice again replaces its line items (`app.pipeline.save`), and with them every row
that belongs to a line: `user` warranties, the sold or disposed mark and photos. `snapshot` takes
those rows before the old lines go; `restore` puts them on the new line with the same number.
Rows of a line number the new reading doesn't have are dropped (a photo's file stays under the
document's folder until the document is deleted). Rows the pipeline writes itself (invoice and
default warranties) are not kept: it works them out again.
"""

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.models import Asset, AssetPhoto, LineItem, Warranty
from app.models.warranty import WarrantySource

log = logging.getLogger(__name__)

_WARRANTY = (
    "kind",
    "source",
    "period_months",
    "starts_on",
    "ends_on",
    "provider",
    "serial_no",
    "return_by",
    "created_at",
)
_ASSET = ("status", "status_on", "created_at")
_PHOTO = ("id", "file_key", "original_filename", "size_bytes", "width", "height", "created_at")


@dataclass
class Snapshot:
    # line number → rows of that line, each as its column values
    warranties: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    assets: dict[int, dict[str, Any]] = field(default_factory=dict)
    photos: dict[int, list[dict[str, Any]]] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.warranties or self.assets or self.photos)


def _rows(
    db: Session, model: Any, columns: tuple[str, ...], *where: Any
) -> list[tuple[uuid.UUID, dict[str, Any]]]:
    """(line item id, column values) of each matching row, read as plain columns: no ORM objects
    stay in the session to go stale when the old lines are deleted."""
    query = select(model.line_item_id, *(getattr(model, name) for name in columns)).where(*where)
    return [(row[0], dict(zip(columns, row[1:], strict=True))) for row in db.execute(query)]


def snapshot(db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID) -> Snapshot:
    """The user's rows on the invoice's line items, by line number."""
    out = Snapshot()
    line_no = {
        line_id: number
        for line_id, number in db.execute(
            select(LineItem.id, LineItem.line_no).where(
                LineItem.invoice_id == invoice_id, LineItem.user_id == user_id
            )
        )
    }
    if not line_no:
        return out
    for line_id, values in _rows(
        db,
        Warranty,
        _WARRANTY,
        Warranty.user_id == user_id,
        Warranty.line_item_id.in_(line_no),
        Warranty.source == WarrantySource.USER.value,
    ):
        out.warranties.setdefault(line_no[line_id], []).append(values)
    for line_id, values in _rows(
        db, Asset, _ASSET, Asset.user_id == user_id, Asset.line_item_id.in_(line_no)
    ):
        out.assets[line_no[line_id]] = values
    for line_id, values in _rows(
        db,
        AssetPhoto,
        _PHOTO,
        AssetPhoto.user_id == user_id,
        AssetPhoto.line_item_id.in_(line_no),
    ):
        out.photos.setdefault(line_no[line_id], []).append(values)
    return out


def restore(db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID, kept: Snapshot) -> int:
    """Put the snapshot's rows on the invoice's new line items with the same numbers; returns how
    many line numbers were dropped because the new reading has no such line."""
    if not kept:
        return 0
    new_ids = {
        number: line_id
        for number, line_id in db.execute(
            select(LineItem.line_no, LineItem.id).where(
                LineItem.invoice_id == invoice_id, LineItem.user_id == user_id
            )
        )
    }
    numbers = set(kept.warranties) | set(kept.assets) | set(kept.photos)
    dropped = numbers - set(new_ids)
    base = {"user_id": user_id}
    warranties = [
        {**base, **row, "invoice_id": invoice_id, "line_item_id": new_ids[n]}
        for n, rows in kept.warranties.items()
        if n in new_ids
        for row in rows
    ]
    assets = [
        {**base, **row, "line_item_id": new_ids[n]}
        for n, row in kept.assets.items()
        if n in new_ids
    ]
    photos = [
        {**base, **row, "line_item_id": new_ids[n]}
        for n, rows in kept.photos.items()
        if n in new_ids
        for row in rows
    ]
    if warranties:
        db.execute(insert(Warranty), warranties)
    if assets:
        db.execute(insert(Asset), assets)
    if photos:
        db.execute(insert(AssetPhoto), photos)
    if dropped:
        log.info(
            "assets: invoice %s read again without line(s) %s; their warranties, status and "
            "photos were dropped",
            invoice_id,
            sorted(dropped),
        )
    return len(dropped)

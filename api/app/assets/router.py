"""The Assets and warranties tab's API (S-20.2, architecture §12).

    GET    /assets                                  every asset with its warranty status
    GET    /assets/{line_id}                        one asset: its warranties and photos
    PUT    /assets/{line_id}/warranties/{kind}      set the standard or extended warranty
                                                    (source becomes `user`)
    PUT    /assets/{line_id}/status                 owned, sold or disposed
    POST   /assets/{line_id}/photos                 add a photo of a warranty card or label
    GET    /assets/{line_id}/photos/{photo_id}      the photo (JPEG)
    DELETE /assets/{line_id}/photos/{photo_id}      remove it

An asset's id is its line item's id. The invoice itself downloads from
`GET /documents/{document_id}/file`.

None of these answer during an admin's "view as" (403, `app.auth.deps`): admins don't see this tab
yet (backlog). "Paid with" names the accounts whose transactions paid the item's invoice
(S-28.3, `app.matching.paid_with`); empty until a statement row is linked to it.
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi import status as http
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.assets import photos as photo_store
from app.assets import service
from app.assets.service import (
    EXPIRING_DAYS,
    AssetNotFound,
    AssetRow,
    BadWarranty,
    WarrantyForm,
    WarrantyStatus,
    counts,
    get_asset,
    list_assets,
    save_warranty,
    set_status,
    warranty_status,
)
from app.auth.deps import CurrentUser, UserDB
from app.matching.paid_with import PaidWith, paid_with
from app.models import AssetStatus, Warranty
from app.models.warranty import WarrantyKind
from app.storage import Storage, get_storage
from app.warranties.service import MAX_MONTHS

router = APIRouter(prefix="/assets", tags=["assets"], responses={401: {}})
StorageDep = Annotated[Storage, Depends(get_storage)]

NOT_FOUND = "Item not found."
PHOTO_NOT_FOUND = "Photo not found."
FILE_MISSING = "The photo's file is missing."


# --- Schemas ---


class WarrantyOut(BaseModel):
    kind: WarrantyKind
    source: str  # invoice, default or user
    period_months: int
    starts_on: dt.date
    ends_on: dt.date
    provider: str | None
    serial_no: str | None
    return_by: dt.date | None


class AssetRowOut(BaseModel):
    id: uuid.UUID  # the line item's id
    invoice_id: uuid.UUID
    document_id: uuid.UUID
    item: str
    brand: str | None
    model: str | None
    product: str | None
    category: str | None
    merchant: str | None
    date: dt.date | None
    currency: str | None
    price: Decimal | None  # in the invoice currency
    price_aed: Decimal | None
    status: AssetStatus
    status_on: dt.date | None
    warranty_status: WarrantyStatus
    warranty_ends_on: dt.date | None
    warranty_source: str | None
    warranty_kind: WarrantyKind | None
    serial_no: str | None
    return_by: dt.date | None
    # What paid for its invoice (S-28.3), oldest first; empty until a payment is linked.
    paid_with: list[PaidWith] = []


class AssetCounts(BaseModel):
    active: int
    expiring: int
    expired: int
    none: int


class AssetList(BaseModel):
    items: list[AssetRowOut]
    counts: AssetCounts  # owned items only
    expiring_days: int


class PhotoOut(BaseModel):
    id: uuid.UUID
    filename: str
    width: int
    height: int
    created_at: dt.datetime


class AssetDetail(AssetRowOut):
    invoice_no: str | None
    qty: Decimal | None
    document_filename: str
    document_mime: str
    warranties: list[WarrantyOut]
    photos: list[PhotoOut]


class WarrantyIn(BaseModel):
    period_months: int = Field(ge=1, le=MAX_MONTHS)
    starts_on: dt.date
    provider: str | None = Field(default=None, max_length=200)
    serial_no: str | None = Field(default=None, max_length=200)
    return_by: dt.date | None = None


class StatusIn(BaseModel):
    status: AssetStatus
    on: dt.date | None = None


# --- Helpers ---


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _warranty(w: Warranty) -> WarrantyOut:
    return WarrantyOut(
        kind=WarrantyKind(w.kind),
        source=w.source,
        period_months=w.period_months,
        starts_on=w.starts_on,
        ends_on=w.ends_on,
        provider=w.provider,
        serial_no=w.serial_no,
        return_by=w.return_by,
    )


def _row(row: AssetRow, on: dt.date, paid: list[PaidWith]) -> dict[str, object]:
    extras = row.line.extras or {}
    covering = row.covering
    standard = row.warranty(WarrantyKind.STANDARD)
    return {
        "id": row.line.id,
        "invoice_id": row.invoice.id,
        "document_id": row.document.id,
        "item": row.line.description_raw,
        "brand": _text(extras.get("brand")),
        "model": _text(extras.get("model")),
        "product": row.product,
        "category": row.category.name if row.category else None,
        "merchant": row.merchant.name if row.merchant else None,
        "date": row.invoice.date,
        "currency": row.invoice.currency,
        "price": row.price,
        "price_aed": row.price_aed,
        "status": row.status,
        "status_on": row.status_on,
        "warranty_status": warranty_status(covering.ends_on if covering else None, on),
        "warranty_ends_on": covering.ends_on if covering else None,
        "warranty_source": covering.source if covering else None,
        "warranty_kind": WarrantyKind(covering.kind) if covering else None,
        "serial_no": row.serial_no,
        "return_by": standard.return_by if standard else None,
        "paid_with": paid,
    }


def _detail(db: Session, user_id: uuid.UUID, row: AssetRow) -> AssetDetail:
    paid = paid_with(db, user_id, [row.invoice.id]).get(row.invoice.id, [])
    return AssetDetail(
        **_row(row, service.today(), paid),
        invoice_no=row.invoice.invoice_no,
        qty=row.line.qty,
        document_filename=row.document.original_filename,
        document_mime=row.document.mime,
        warranties=[_warranty(w) for w in row.warranties],
        photos=[
            PhotoOut(
                id=p.id,
                filename=p.original_filename,
                width=p.width,
                height=p.height,
                created_at=p.created_at,
            )
            for p in row.photos
        ],
    )


def _not_found() -> HTTPException:
    return HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)


# --- Endpoints ---


@router.get("", response_model=AssetList)
def get_assets(user: CurrentUser, db: UserDB) -> AssetList:
    on = service.today()
    rows = list_assets(db, user.id)
    tally = counts(rows, on)
    paid = paid_with(db, user.id, {row.invoice.id for row in rows})
    return AssetList(
        items=[AssetRowOut(**_row(row, on, paid.get(row.invoice.id, []))) for row in rows],
        counts=AssetCounts(**{status.value: n for status, n in tally.items()}),
        expiring_days=EXPIRING_DAYS,
    )


@router.get("/{line_id}", response_model=AssetDetail, responses={404: {}})
def get_one(line_id: uuid.UUID, user: CurrentUser, db: UserDB) -> AssetDetail:
    try:
        return _detail(db, user.id, get_asset(db, user.id, line_id))
    except AssetNotFound:
        raise _not_found() from None


@router.put(
    "/{line_id}/warranties/{kind}", response_model=AssetDetail, responses={404: {}, 422: {}}
)
def put_warranty(
    line_id: uuid.UUID,
    kind: Literal["standard", "extended"],
    form: WarrantyIn,
    user: CurrentUser,
    db: UserDB,
) -> AssetDetail:
    try:
        row = save_warranty(
            db,
            user.id,
            line_id,
            WarrantyKind(kind),
            WarrantyForm(
                period_months=form.period_months,
                starts_on=form.starts_on,
                provider=form.provider,
                serial_no=form.serial_no,
                return_by=form.return_by,
            ),
        )
    except AssetNotFound:
        db.rollback()
        raise _not_found() from None
    except BadWarranty as error:
        db.rollback()
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from None
    db.commit()
    return _detail(db, user.id, row)


@router.put("/{line_id}/status", response_model=AssetDetail, responses={404: {}})
def put_status(line_id: uuid.UUID, form: StatusIn, user: CurrentUser, db: UserDB) -> AssetDetail:
    on = None if form.status == AssetStatus.OWNED else form.on
    try:
        row = set_status(db, user.id, line_id, form.status, on)
    except AssetNotFound:
        db.rollback()
        raise _not_found() from None
    db.commit()
    return _detail(db, user.id, row)


@router.post(
    "/{line_id}/photos",
    response_model=AssetDetail,
    status_code=http.HTTP_201_CREATED,
    responses={404: {}, 422: {}},
)
def post_photo(
    line_id: uuid.UUID,
    user: CurrentUser,
    db: UserDB,
    storage: StorageDep,
    file: Annotated[UploadFile, File(description="A JPEG, PNG, WebP or HEIC photo")],
) -> AssetDetail:
    try:
        row = photo_store.add_photo(db, storage, user.id, line_id, file.filename, file.file)
    except AssetNotFound:
        db.rollback()
        raise _not_found() from None
    except photo_store.BadPhoto as error:
        db.rollback()
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from None
    db.commit()
    return _detail(db, user.id, row)


@router.get("/{line_id}/photos/{photo_id}", responses={404: {}})
def get_photo(
    line_id: uuid.UUID,
    photo_id: uuid.UUID,
    user: CurrentUser,
    db: UserDB,
    storage: StorageDep,
) -> StreamingResponse:
    try:
        photo = photo_store.get_photo(db, user.id, line_id, photo_id)
    except AssetNotFound:
        raise _not_found() from None
    except photo_store.PhotoNotFound:
        raise HTTPException(http.HTTP_404_NOT_FOUND, PHOTO_NOT_FOUND) from None
    if not storage.exists(photo.file_key):
        raise HTTPException(http.HTTP_404_NOT_FOUND, FILE_MISSING)
    name = photo.original_filename.rsplit(".", 1)[0] + ".jpg"
    return StreamingResponse(
        storage.iter_chunks(photo.file_key),
        media_type="image/jpeg",
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(name, safe='')}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete(
    "/{line_id}/photos/{photo_id}", status_code=http.HTTP_204_NO_CONTENT, responses={404: {}}
)
def delete_photo(
    line_id: uuid.UUID,
    photo_id: uuid.UUID,
    user: CurrentUser,
    db: UserDB,
    storage: StorageDep,
) -> None:
    try:
        key = photo_store.remove_photo(db, user.id, line_id, photo_id)
    except AssetNotFound:
        db.rollback()
        raise _not_found() from None
    except photo_store.PhotoNotFound:
        db.rollback()
        raise HTTPException(http.HTTP_404_NOT_FOUND, PHOTO_NOT_FOUND) from None
    db.commit()
    photo_store.delete_file(storage, key)

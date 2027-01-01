"""Save: an extracted invoice stored as rows (S-7.3, §16).

`save_invoice` reads `documents.extraction` and writes one `invoices` row with its `line_items`:
base-layer fields go to their columns, and category fields and type extras to `extras`.

It is idempotent per document. The invoice is upserted on `document_id`, so it keeps its id (and
its corrections) when the document is processed again, and its line items are replaced, never
added to. What the user said about an item (their warranty, sold or disposed, photos) moves to the
new line with the same number (`app.assets.carry`, S-20.2).

A new reading replaces every value, the user's corrections too (they stay on record in
`corrections`). So when the invoice was reviewed or corrected, it goes back to `unreviewed` and the
reading is marked `review_reset` in `documents.extraction`: the validate stage then sends it to
`needs_review` whatever its checks say (S-36.6). The web warns before a re-read of a corrected
invoice (`corrected_documents`).

The total is converted to AED at the rate for the invoice date (`app.fx.convert`, S-12.2).

A refund (`doc_kind = refund`: a travel refund or a shop's credit note, S-22.2) is money back, so
it is stored negative: when it is printed as a positive amount, every amount of the invoice and its
lines changes sign. Lines already printed negative under a positive total keep their sign (S-34.34),
and a line's unit price and tax follow its total. Every total that adds up invoices then goes down
by it, and the validators' sums still hold. The booking references and PNRs it
prints are kept in `booking_refs`, for `app.documents.bookings`.

The merchant is found or created in the global `merchants` table by normalised name + country
(`normalise_merchant_name`), so "Carrefour Hypermarket L.L.C." and "CARREFOUR HYPERMARKET" are one
merchant in the UAE and another in India.
"""

import logging
import re
import unicodedata
import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import delete, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.assets import carry
from app.documents.filetypes import TEXT
from app.documents.flipkart_travel import read_from_text
from app.documents.refs import normalise_ref
from app.extraction.models import InvoiceExtraction
from app.extraction.models import LineItem as ExtractedLine
from app.fx.convert import conversion_date, to_aed
from app.models import Correction, Document, DocumentPage, Invoice, LineItem, Merchant
from app.models.invoice import REFUND, REVIEW_REVIEWED, REVIEW_UNREVIEWED

log = logging.getLogger(__name__)

# In `documents.extraction`: this reading replaced a reviewed or corrected invoice (S-36.6).
REVIEW_RESET = "review_reset"

# When the country isn't printed, the currency usually tells it (as in extraction, §6).
CURRENCY_COUNTRIES = {"AED": "AE", "INR": "IN"}

# Company-form words dropped from the end of a merchant name; "l l c" is "L.L.C." after punctuation
# is removed.
_LEGAL_SUFFIXES = (
    ("l", "l", "c"),
    ("private", "limited"),
    ("pvt", "ltd"),
    ("fz", "llc"),
    ("llc",),
    ("llp",),
    ("fze",),
    ("fzco",),
    ("fzc",),
    ("pjsc",),
    ("psc",),
    ("plc",),
    ("ltd",),
    ("limited",),
    ("inc",),
    ("co",),
    ("pvt",),
)
_NOT_WORD = re.compile(r"[^\w]+")
_HSN = re.compile(r"^[0-9]{4,8}$")
NAME_MAX = 255

_HEADER_AMOUNTS = ("subtotal", "tax_total", "discount", "shipping", "grand_total")


def normalise_merchant_name(name: str) -> str:
    """Lower case, punctuation and company forms removed: `Carrefour Hypermarket L.L.C.` →
    `carrefour hypermarket`. Returns '' for a name with no letters or digits."""
    text = unicodedata.normalize("NFKC", name).casefold().replace("&", " and ")
    words = [w for w in _NOT_WORD.sub(" ", text).replace("_", " ").split() if w]
    stripped = True
    while stripped:
        stripped = False
        for suffix in _LEGAL_SUFFIXES:
            n = len(suffix)
            if len(words) > n and tuple(words[-n:]) == suffix:
                words = words[:-n]
                stripped = True
                break
    return " ".join(words)[:NAME_MAX]


def country_of(triage: dict[str, Any], currency: str | None) -> str | None:
    """The document's country: triage's two-letter code, else the one its currency implies."""
    country = triage.get("country")
    if isinstance(country, str) and re.fullmatch(r"[A-Za-z]{2}", country):
        return country.upper()
    return CURRENCY_COUNTRIES.get((currency or "").upper())


def find_or_create_merchant(
    db: Session, name: str, country: str | None, platform: str | None
) -> uuid.UUID | None:
    """The id of the merchant with this name's normalised form in `country`, created if new.
    None when the name normalises to nothing."""
    normalised = normalise_merchant_name(name)
    if not normalised:
        return None
    merchant_id: uuid.UUID | None = db.scalar(
        insert(Merchant)
        .values(
            name=name.strip()[:NAME_MAX],
            normalised_name=normalised,
            country=country,
            platform=platform[:100] if platform else None,
        )
        # A real invoice now uses a demo merchant (S-14.1): it is no longer demo-only, so
        # `make clear-demo` keeps it. Otherwise an existing merchant is left untouched.
        .on_conflict_do_update(
            constraint="uq_merchants_normalised_name_country",
            set_={"is_demo": False},
            where=Merchant.is_demo.is_(True),
        )
        .returning(Merchant.id)
    )
    if merchant_id is not None:
        return merchant_id
    return db.scalars(
        select(Merchant.id).where(
            Merchant.normalised_name == normalised,
            Merchant.country.is_not_distinct_from(country),
        )
    ).one()


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _nonempty(**parts: Any) -> dict[str, Any]:
    return {key: value for key, value in parts.items() if value}


def _line_row(line: ExtractedLine, line_no: int) -> dict[str, Any]:
    type_fields = dict(line.extras)
    hsn = type_fields.get("hsn_code")
    hsn_code = hsn if isinstance(hsn, str) and _HSN.match(hsn) else None
    if hsn_code is not None:
        del type_fields["hsn_code"]
    return {
        "line_no": line_no,
        "description_raw": line.description,
        "qty": line.qty,
        "unit": line.unit,
        "unit_price": line.unit_price,
        "line_total": line.line_total,
        "tax_rate": line.tax_rate,
        "tax_amount": line.tax_amount,
        "hsn_code": hsn_code,
        "extras": _nonempty(category_fields=line.model_extra, type_fields=type_fields),
    }


def booking_refs(category_fields: dict[str, Any]) -> list[str]:
    """The booking reference, the supplier references and each segment's PNR a travel document
    prints, as `normalise_ref` writes them, each once, in printed order."""
    raw: list[Any] = [category_fields.get("booking_reference")]
    supplier = category_fields.get("supplier_references")
    if isinstance(supplier, list):
        raw.extend(supplier)
    segments = category_fields.get("segments")
    if isinstance(segments, list):
        raw.extend(seg.get("pnr") for seg in segments if isinstance(seg, dict))
    refs: list[str] = []
    for value in raw:
        ref = normalise_ref(value) if isinstance(value, str) else None
        if ref is not None and ref not in refs:
            refs.append(ref)
    return refs


def _refund_line(line: ExtractedLine, flip: bool) -> ExtractedLine:
    """A refund's line, its total negated when `flip`. Its unit price and tax take the sign of
    that total (a total of zero counts as money back), whatever sign each was read with."""
    total = line.line_total
    if total is not None and flip:
        total = -total
    sign = 1 if total is not None and total > 0 else -1
    unit_sign = -sign if line.qty is not None and line.qty < 0 else sign
    return line.model_copy(
        update={
            "line_total": total,
            "unit_price": None if line.unit_price is None else unit_sign * abs(line.unit_price),
            "tax_amount": None if line.tax_amount is None else sign * abs(line.tax_amount),
        }
    )


def as_refund(invoice: InvoiceExtraction) -> InvoiceExtraction:
    """A refund printed as a positive amount, with every amount of the invoice and its lines
    negated; one already printed negative is left as it is. Signs change rather than taking
    absolute values, so a cancellation fee kept back still adds up. Lines that already add up to
    a negative amount keep their totals: only the invoice's own amounts were read without a sign
    (Amazon.in credit notes, S-34.34)."""
    total = invoice.grand_total if invoice.grand_total is not None else invoice.subtotal
    if total is None or total <= 0:
        return invoice

    flip_lines = sum(line.line_total or 0 for line in invoice.line_items) >= 0
    return invoice.model_copy(
        update={
            **{n: -v for n in _HEADER_AMOUNTS if (v := getattr(invoice, n)) is not None},
            "line_items": [_refund_line(line, flip_lines) for line in invoice.line_items],
        }
    )


def _uuid(value: Any) -> uuid.UUID | None:
    """A UUID stored as text in the extraction, or None."""
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def _corrected(invoice_id: Any) -> Any:
    return exists().where(Correction.invoice_id == invoice_id)


def corrected_documents(db: Session, document_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    """Those of `document_ids` whose invoice has the user's corrections: reading one again
    replaces them, so the web asks first (S-36.6)."""
    ids = list(document_ids)
    if not ids:
        return set()
    return set(
        db.scalars(
            select(Invoice.document_id).where(Invoice.document_id.in_(ids), _corrected(Invoice.id))
        )
    )


def _checked_by_user(db: Session, document_id: uuid.UUID) -> bool:
    """The document's invoice was reviewed or corrected: a new reading needs a new look."""
    return bool(
        db.scalar(
            select(
                exists().where(
                    Invoice.document_id == document_id,
                    (Invoice.review_status == REVIEW_REVIEWED) | _corrected(Invoice.id),
                )
            )
        )
    )


def save_invoice(db: Session, document: Document) -> uuid.UUID:
    """Store the document's extraction as its invoice and line items; returns the invoice id.
    Running it again updates the same invoice and replaces its line items."""
    extraction = document.extraction
    if not extraction:
        raise ValueError(f"document {document.id} has no extraction to save")
    data = extraction["data"]
    invoice = InvoiceExtraction.model_validate(data)
    if document.mime == TEXT.mime:
        pages = db.scalars(
            select(DocumentPage.text)
            .where(DocumentPage.document_id == document.id)
            .order_by(DocumentPage.page_no)
        )
        invoice = read_from_text(invoice, document.mime, "\n".join(p or "" for p in pages))
    if document.doc_kind == REFUND:
        invoice = as_refund(invoice)
    triage = document.triage or {}
    checked = _checked_by_user(db, document.id)

    country = country_of(triage, invoice.currency)
    merchant_name = invoice.merchant or triage.get("merchant_name")
    merchant_id = (
        find_or_create_merchant(db, merchant_name, country, _text(triage.get("platform")))
        if isinstance(merchant_name, str)
        else None
    )

    aed = to_aed(
        db,
        invoice.grand_total,
        invoice.currency,
        conversion_date(invoice.date, document.created_at),
    )
    values: dict[str, Any] = {
        "merchant_id": merchant_id,
        "doc_kind": document.doc_kind,
        "invoice_no": invoice.invoice_no,
        "order_no": invoice.order_no,
        "booking_refs": booking_refs(invoice.category_fields),
        "date": invoice.date,
        "country": country,
        "currency": invoice.currency,
        "subtotal": invoice.subtotal,
        "tax_total": invoice.tax_total,
        "discount": invoice.discount,
        "shipping": invoice.shipping,
        "grand_total": invoice.grand_total,
        "fx_rate": aed.fx_rate,
        "grand_total_aed": aed.grand_total_aed,
        "payment_method": invoice.payment_method,
        "card_last4": invoice.card_last4,
        "extras": _nonempty(
            category=(extraction.get("schema") or {}).get("category"),
            category_fields=invoice.category_fields,
            type_fields=invoice.extras,
        ),
        "raw_extraction": data,
        "provisional": bool(extraction.get("provisional", True)),
        "type_version_id": _uuid(extraction.get("type_version_id")),
    }
    if checked:
        values |= {"review_status": REVIEW_UNREVIEWED, "reviewed_at": None}
        document.extraction = {**extraction, REVIEW_RESET: True}
    statement = insert(Invoice).values(user_id=document.user_id, document_id=document.id, **values)
    invoice_id: uuid.UUID = db.scalars(
        statement.on_conflict_do_update(
            constraint="uq_invoices_document_id",
            set_={**values, "updated_at": func.now()},
        ).returning(Invoice.id)
    ).one()

    kept = carry.snapshot(db, document.user_id, invoice_id)
    db.execute(delete(LineItem).where(LineItem.invoice_id == invoice_id))
    lines = [
        {**_line_row(line, n), "user_id": document.user_id, "invoice_id": invoice_id}
        for n, line in enumerate(invoice.line_items, start=1)
    ]
    if lines:
        db.execute(insert(LineItem), lines)
    carry.restore(db, document.user_id, invoice_id, kept)
    db.flush()
    log.info(
        "save: document %s saved as invoice %s with %d line(s)",
        document.id,
        invoice_id,
        len(lines),
    )
    return invoice_id

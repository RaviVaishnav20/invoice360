"""`make eval-draft-labels`: `expected.draft.json` from what the pipeline read (S-9.1).

The draft has the shape of the templates in `evals/templates/`, filled from the run: the triage
answer in the label's words (`merchant_name` → `merchant`, `receipts_in_image` →
`receipt_count`, `digital_pdf` → `pdf`), the extraction as returned, and the final status as
`expected_status`. Non-bills get `reason: null`, to pick from the list in evals/README.md.

You check every value against the document, fix it, and rename the file to `expected.json`. The
draft never replaces an `expected.json`; an older draft is overwritten.
"""

import datetime as dt
import json
from pathlib import Path
from typing import Any

from app.evaluation.metrics import SOURCE_KINDS, Outcome, bill_pages, is_not_a_bill
from app.evaluation.samples import DRAFT, Sample

DRAFT_NOTE = "Draft from the pipeline: check every value, then rename to expected.json."

_TRIAGE_KEYS = (
    ("is_bill", "is_bill"),
    ("doc_kind", "doc_kind"),
    ("merchant", "merchant_name"),
    ("platform", "platform"),
    ("country", "country"),
    ("currency", "currency"),
    ("language", "language"),
    ("category", "category"),
    ("receipt_count", "receipts_in_image"),
)
_EXTRACTION_KEYS = (
    "merchant",
    "invoice_no",
    "order_no",
    "date",
    "currency",
    "subtotal",
    "tax_total",
    "discount",
    "shipping",
    "grand_total",
    "payment_method",
    "card_last4",
)
_LINE_KEYS = ("description", "qty", "unit", "unit_price", "line_total", "tax_rate", "tax_amount")


def _source_kind(triage: dict[str, Any]) -> Any:
    value = triage.get("source_kind")
    return SOURCE_KINDS.get(str(value), value)


def _line(line: dict[str, Any]) -> dict[str, Any]:
    out = {key: line.get(key) for key in _LINE_KEYS}
    # Category-layer line fields (e.g. grocery `weighed`) are kept as returned.
    out.update({k: v for k, v in line.items() if k not in _LINE_KEYS and k != "extras"})
    out["extras"] = line.get("extras") or {}
    return out


def draft_label(sample: Sample, outcome: Outcome, today: dt.date | None = None) -> dict[str, Any]:
    triage = outcome.triage or {}
    pages = len(sample.files)
    label: dict[str, Any] = {
        "sample": {
            "set": sample.set,
            "file": sample.files[0].name if pages == 1 else None,
            "pages": pages,
            "labelled_by": "draft",
            "labelled_on": (today or dt.date.today()).isoformat(),
            "notes": DRAFT_NOTE,
        },
        "expected_status": outcome.status,
    }
    if is_not_a_bill(triage):
        label["triage"] = {
            "is_bill": False,
            "doc_kind": "not_a_bill",
            "reason": None,
            "source_kind": _source_kind(triage),
        }
        return label
    label["triage"] = {
        **{label_key: triage.get(key) for label_key, key in _TRIAGE_KEYS},
        "source_kind": _source_kind(triage),
    }
    parts = bill_pages(triage)
    if len(parts) > 1:  # split into parts (S-34.11)
        label["triage"]["bill_pages"] = parts
    data = outcome.extraction
    if data is not None:
        label["extraction"] = {
            **{key: data.get(key) for key in _EXTRACTION_KEYS},
            "line_items": [_line(line) for line in data.get("line_items") or []],
            "category_fields": data.get("category_fields") or {},
            "extras": data.get("extras") or {},
        }
    return label


def write_draft(sample: Sample, outcome: Outcome) -> Path:
    path = sample.folder / DRAFT
    text = json.dumps(draft_label(sample, outcome), indent=2, ensure_ascii=False)
    path.write_text(text + "\n", encoding="utf-8")
    return path

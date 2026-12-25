"""Scores of an eval run against the hand-checked `expected.json` files (§17, evals/README.md).

- **Status**: the document's final status against `expected_status` (full runs only).
- **Triage**: `doc_kind` accuracy, per-field accuracy of the other labelled triage fields, and
  `not_a_bill` precision and recall. `bill_pages` (S-34.11) is the parts the document is cut into,
  as `[first, last]` page ranges, against the parts triage's `bills` give (`part_ranges`).
- **Fields**: exact for IDs, dates, currency, payment method and card digits; within ±0.01 for
  amounts; fuzzy for the merchant. A field labelled `null` must come back `null`. Keys labelled
  in `extras` and `category_fields` are scored too.
- **Line items**: matched one to one (fuzzy description, line total within ±0.01), as F1.

Everything here is pure: it reads an `Outcome` (what the run produced) and the label, and returns
numbers and field names, never values.
"""

import difflib
import re
import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from app.documents.splitting import part_ranges

TOLERANCE = Decimal("0.01")
FUZZY_THRESHOLD = 0.85
NOT_A_BILL = "not_a_bill"

AMOUNT_FIELDS = ("subtotal", "tax_total", "discount", "shipping", "grand_total")
EXACT_FIELDS = ("invoice_no", "order_no", "date", "currency", "payment_method", "card_last4")
FUZZY_FIELDS = ("merchant",)
BASE_FIELDS = (*FUZZY_FIELDS, *EXACT_FIELDS, *AMOUNT_FIELDS)

# Label name → (triage output key, how it is compared). Labels not listed (e.g. `reason`, which is
# a fixed list in labels but free text from the model) are not scored.
TRIAGE_FIELDS: dict[str, tuple[str, str]] = {
    "is_bill": ("is_bill", "exact"),
    "doc_kind": ("doc_kind", "exact"),
    "merchant": ("merchant_name", "fuzzy"),
    "platform": ("platform", "text"),
    "country": ("country", "text"),
    "currency": ("currency", "text"),
    "language": ("language", "text"),
    "category": ("category", "exact"),
    "receipt_count": ("receipts_in_image", "exact"),
    "source_kind": ("source_kind", "source"),
}
# The model's source kinds, in the label's words.
SOURCE_KINDS = {"digital_pdf": "pdf", "scan": "pdf"}

_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")
_NON_WORD = re.compile(r"[^0-9a-z]+")


@dataclass
class StageUsage:
    """What one document's AI calls of one stage cost (from its `llm_calls` rows)."""

    calls: int = 0
    priced_calls: int = 0
    cost_usd: Decimal = Decimal(0)
    latency_ms: int = 0


@dataclass
class Outcome:
    """What the pipeline did with one sample. Holds document values: never written to reports."""

    sample_id: str
    set: str
    stages: tuple[str, ...]  # the stages the run asked for
    status: str | None = None  # the document's final status
    error: str | None = None  # an error's class name when the run itself broke
    triage: dict[str, Any] | None = None
    extraction: dict[str, Any] | None = None  # `documents.extraction["data"]`
    calls: int = 0
    priced_calls: int = 0
    cost_usd: Decimal = Decimal(0)
    cost_aed: Decimal = Decimal(0)
    latency_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    models: frozenset[str] = frozenset()
    prompt_versions: frozenset[str] = frozenset()
    seconds: float = 0.0  # wall time for the whole sample
    stage_usage: dict[str, StageUsage] = field(default_factory=dict)  # by AI stage name
    type_key: str | None = None  # the invoice type it was extracted with (S-33.1)
    type_version: int | None = None


@dataclass(frozen=True)
class LineCounts:
    matched: int
    expected: int
    predicted: int

    @property
    def f1(self) -> float:
        return f1(self.matched, self.expected, self.predicted)


@dataclass
class SampleScore:
    """Scores of one sample: booleans and field names, never values."""

    sample_id: str
    set: str
    status: str | None
    expected_status: str | None
    error: str | None
    status_ok: bool | None = None
    triage_ok: bool | None = None
    triage_fields: dict[str, bool] = field(default_factory=dict)
    expected_nab: bool = False
    predicted_nab: bool | None = None
    fields: dict[str, bool] = field(default_factory=dict)
    lines: LineCounts | None = None
    calls: int = 0
    priced_calls: int = 0
    cost_usd: Decimal = Decimal(0)
    cost_aed: Decimal = Decimal(0)
    latency_ms: int = 0
    type: str | None = None  # `amazon.in.tax_invoice v2`; None when no invoice was saved
    stage_usage: dict[str, StageUsage] = field(default_factory=dict)  # by AI stage name

    @property
    def wrong_fields(self) -> list[str]:
        return sorted(name for name, ok in self.fields.items() if not ok)

    @property
    def wrong_triage(self) -> list[str]:
        return sorted(name for name, ok in self.triage_fields.items() if not ok)


# --- comparisons -----------------------------------------------------------------------------


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | Decimal):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, str) and _NUMBER.fullmatch(value.strip().replace(",", "")):
        try:
            return Decimal(value.strip().replace(",", ""))
        except InvalidOperation:
            return None
    return None


def _normal(text: Any) -> str:
    return _NON_WORD.sub(" ", str(text).casefold()).strip()


def similarity(a: Any, b: Any) -> float:
    """0 to 1 likeness of two texts after case, spaces and punctuation are ignored."""
    left, right = _normal(a), _normal(b)
    if left == right:
        return 1.0
    return difflib.SequenceMatcher(None, left, right).ratio()


def same_amount(expected: Any, actual: Any) -> bool:
    if expected is None or actual is None:
        return expected is None and actual is None
    left, right = _decimal(expected), _decimal(actual)
    return left is not None and right is not None and abs(left - right) <= TOLERANCE


def same_fuzzy(expected: Any, actual: Any) -> bool:
    if expected is None or actual is None:
        return expected is None and actual is None
    return similarity(expected, actual) >= FUZZY_THRESHOLD


def same_exact(expected: Any, actual: Any) -> bool:
    if expected is None or actual is None:
        return expected is None and actual is None
    if isinstance(expected, str) and isinstance(actual, str):
        return expected.strip() == actual.strip()
    return bool(expected == actual)


def same_text(expected: Any, actual: Any) -> bool:
    """Exact, ignoring case and surrounding spaces."""
    if isinstance(expected, str) and isinstance(actual, str):
        return expected.strip().casefold() == actual.strip().casefold()
    return same_exact(expected, actual)


def same_value(expected: Any, actual: Any) -> bool:
    """For `extras` and `category_fields`: numbers within ±0.01, other values exact (text ignoring
    case)."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        return expected is actual
    if _decimal(expected) is not None and _decimal(actual) is not None:
        return same_amount(expected, actual)
    return same_text(expected, actual)


# --- per-sample scores -----------------------------------------------------------------------


def f1(matched: int, expected: int, predicted: int) -> float:
    if expected == 0 and predicted == 0:
        return 1.0
    if matched == 0:
        return 0.0
    precision, recall = matched / predicted, matched / expected
    return 2 * precision * recall / (precision + recall)


def match_lines(expected: Sequence[dict[str, Any]], actual: Sequence[dict[str, Any]]) -> int:
    """How many lines pair up one to one: description fuzzy and line total within ±0.01. Pairs
    are taken best description match first."""
    candidates = sorted(
        (
            (similarity(e.get("description"), a.get("description")), i, j)
            for i, e in enumerate(expected)
            for j, a in enumerate(actual)
            if same_fuzzy(e.get("description"), a.get("description"))
            and same_amount(e.get("line_total"), a.get("line_total"))
        ),
        reverse=True,
    )
    used_e: set[int] = set()
    used_a: set[int] = set()
    for _, i, j in candidates:
        if i not in used_e and j not in used_a:
            used_e.add(i)
            used_a.add(j)
    return len(used_e)


def score_fields(expected: dict[str, Any], actual: dict[str, Any] | None) -> dict[str, bool]:
    """Field name → right or wrong. No extraction at all makes every labelled field wrong."""
    scores: dict[str, bool] = {}
    for name in BASE_FIELDS:
        if name not in expected:
            continue
        if actual is None:
            scores[name] = False
        elif name in AMOUNT_FIELDS:
            scores[name] = same_amount(expected[name], actual.get(name))
        elif name in FUZZY_FIELDS:
            scores[name] = same_fuzzy(expected[name], actual.get(name))
        elif name == "currency":
            scores[name] = same_text(expected[name], actual.get(name))
        else:
            scores[name] = same_exact(expected[name], actual.get(name))
    for group in ("extras", "category_fields"):
        labelled = expected.get(group) or {}
        got = (actual or {}).get(group) or {}
        for key, value in labelled.items():
            scores[f"{group}.{key}"] = actual is not None and same_value(value, got.get(key))
    return scores


def bill_pages(triage: dict[str, Any]) -> list[list[int]]:
    """The parts a triage answer cuts its document into, as `[first, last]` page ranges. The page
    count is the number of pages triage saw (one `receipts_per_page` entry each)."""
    bills = triage.get("bills") or []
    pages = len(triage.get("receipts_per_page") or []) or max(
        (int(b.get("last_page") or 0) for b in bills if isinstance(b, dict)), default=0
    )
    return [[first, last] for first, last in part_ranges(bills, pages)]


def score_triage(expected: dict[str, Any], actual: dict[str, Any] | None) -> dict[str, bool]:
    scores: dict[str, bool] = {}
    if "bill_pages" in expected:
        scores["bill_pages"] = actual is not None and bill_pages(actual) == [
            list(r) for r in expected["bill_pages"]
        ]
    for label, (key, how) in TRIAGE_FIELDS.items():
        if label not in expected:
            continue
        if actual is None:
            scores[label] = False
            continue
        value = actual.get(key)
        if how == "fuzzy":
            scores[label] = same_fuzzy(expected[label], value)
        elif how == "text":
            scores[label] = same_text(expected[label], value)
        elif how == "source":
            scores[label] = same_text(expected[label], SOURCE_KINDS.get(str(value), value))
        else:
            scores[label] = same_exact(expected[label], value)
    return scores


def is_not_a_bill(triage: dict[str, Any]) -> bool:
    return triage.get("is_bill") is False or triage.get("doc_kind") == NOT_A_BILL


def type_label(key: str | None, version: int | None) -> str | None:
    """How reports name a type version: `amazon.in.tax_invoice v2`."""
    if key is None:
        return None
    return f"{key} v{version}" if version is not None else key


def score_sample(outcome: Outcome, expected: dict[str, Any]) -> SampleScore:
    """Score one sample's outcome against its label."""
    exp_triage = expected.get("triage") or {}
    exp_status = expected.get("expected_status")
    expected_nab = is_not_a_bill(exp_triage) or exp_status == NOT_A_BILL
    score = SampleScore(
        sample_id=outcome.sample_id,
        set=outcome.set,
        status=outcome.status,
        expected_status=exp_status,
        error=outcome.error,
        expected_nab=expected_nab,
        calls=outcome.calls,
        priced_calls=outcome.priced_calls,
        cost_usd=outcome.cost_usd,
        cost_aed=outcome.cost_aed,
        latency_ms=outcome.latency_ms,
        type=type_label(outcome.type_key, outcome.type_version),
        stage_usage=dict(outcome.stage_usage),
    )
    if "validate" in outcome.stages and exp_status is not None:
        score.status_ok = outcome.status == exp_status

    if exp_triage:
        score.triage_fields = score_triage(exp_triage, outcome.triage)
        if "doc_kind" in exp_triage:
            score.triage_ok = score.triage_fields["doc_kind"]
    score.predicted_nab = is_not_a_bill(outcome.triage) if outcome.triage is not None else False

    exp_extraction = expected.get("extraction")
    if "extract" in outcome.stages and exp_extraction and not expected_nab:
        actual = outcome.extraction
        score.fields = score_fields(exp_extraction, actual)
        exp_lines = exp_extraction.get("line_items") or []
        got_lines = (actual or {}).get("line_items") or []
        score.lines = LineCounts(match_lines(exp_lines, got_lines), len(exp_lines), len(got_lines))
    return score


# --- aggregates ------------------------------------------------------------------------------


def _ratio(hits: int, total: int) -> float | None:
    return hits / total if total else None


def _percentile(values: Sequence[int], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return float(ordered[index])


@dataclass
class Summary:
    """Aggregate scores of a group of samples (a set, or all of them)."""

    name: str
    samples: int
    errors: int
    status_acc: float | None
    triage_acc: float | None
    nab_precision: float | None
    nab_recall: float | None
    field_acc: float | None
    line_precision: float | None
    line_recall: float | None
    line_f1: float | None
    field_acc_by_name: dict[str, float]
    triage_acc_by_name: dict[str, float]
    calls: int
    unpriced_calls: int
    cost_usd: Decimal
    cost_aed: Decimal
    cost_usd_per_doc: Decimal | None
    latency_ms_median: float | None
    latency_ms_p90: float | None


def _by_name(maps: Iterable[dict[str, bool]]) -> dict[str, float]:
    hits: dict[str, list[bool]] = {}
    for scores in maps:
        for name, ok in scores.items():
            hits.setdefault(name, []).append(ok)
    return {name: sum(v) / len(v) for name, v in sorted(hits.items())}


def summarise(name: str, scores: Sequence[SampleScore]) -> Summary:
    status = [s.status_ok for s in scores if s.status_ok is not None]
    triage = [s.triage_ok for s in scores if s.triage_ok is not None]
    tp = sum(1 for s in scores if s.expected_nab and s.predicted_nab)
    fp = sum(1 for s in scores if not s.expected_nab and s.predicted_nab)
    fn = sum(1 for s in scores if s.expected_nab and not s.predicted_nab)
    fields = [ok for s in scores for ok in s.fields.values()]
    lines = [s.lines for s in scores if s.lines is not None]
    matched = sum(c.matched for c in lines)
    expected = sum(c.expected for c in lines)
    predicted = sum(c.predicted for c in lines)
    latencies = [s.latency_ms for s in scores if s.calls]
    cost_usd = sum((s.cost_usd for s in scores), Decimal(0))
    calls = sum(s.calls for s in scores)
    return Summary(
        name=name,
        samples=len(scores),
        errors=sum(1 for s in scores if s.error),
        status_acc=_ratio(sum(status), len(status)),
        triage_acc=_ratio(sum(triage), len(triage)),
        nab_precision=_ratio(tp, tp + fp),
        nab_recall=_ratio(tp, tp + fn),
        field_acc=_ratio(sum(fields), len(fields)),
        line_precision=_ratio(matched, predicted) if lines else None,
        line_recall=_ratio(matched, expected) if lines else None,
        line_f1=f1(matched, expected, predicted) if lines else None,
        field_acc_by_name=_by_name(s.fields for s in scores),
        triage_acc_by_name=_by_name(s.triage_fields for s in scores),
        calls=calls,
        unpriced_calls=calls - sum(s.priced_calls for s in scores),
        cost_usd=cost_usd,
        cost_aed=sum((s.cost_aed for s in scores), Decimal(0)),
        cost_usd_per_doc=(cost_usd / len(scores)).quantize(Decimal("0.000001")) if scores else None,
        latency_ms_median=statistics.median(latencies) if latencies else None,
        latency_ms_p90=_percentile(latencies, 0.9),
    )


def summarise_sets(scores: Sequence[SampleScore]) -> tuple[list[Summary], Summary]:
    """One summary per set, in name order, and one for every sample."""
    sets = sorted({s.set for s in scores})
    return (
        [summarise(name, [s for s in scores if s.set == name]) for name in sets],
        summarise("all", scores),
    )


NO_TYPE = "(no type)"


def summarise_types(scores: Sequence[SampleScore]) -> list[Summary]:
    """One summary per type version the samples were extracted with, in name order; samples with
    no invoice (not a bill, failed, stopped early) go under `NO_TYPE`, last."""
    names = sorted({s.type for s in scores if s.type is not None})
    groups = [summarise(name, [s for s in scores if s.type == name]) for name in names]
    untyped = [s for s in scores if s.type is None]
    if untyped:
        groups.append(summarise(NO_TYPE, untyped))
    return groups

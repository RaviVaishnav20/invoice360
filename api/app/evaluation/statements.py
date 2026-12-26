"""Statements read two ways: from the page images, and text first (S-34.24, `make eval-statements`).

Each sample under `<root>/statements/<bank>/<sample>/` (one PDF, and an `expected.json` when it
is labelled) is uploaded as "Bank or card statement", so triage makes no call, and read through
the extract stage twice in a temporary database: with `STATEMENT_TEXT_FIRST` off (every page from
its image), then on (digital pages from their text, the image only when the text doesn't add up).
Each way gets its own eval user, so the second upload isn't a duplicate of the first.

Per sample and way:

- **rows found**, and with a label, **rows right**: an expected row is found when a read row has
  its date, amount and direction, and its balance when the label gives one (each read row counts
  once). **Extra rows** are those found beyond the rows right;
- **checks**: the balance checks' result of each statement read (S-25.3): ok, failed or none;
- **pages** read from text, and read again from their image;
- **tokens and cost per page** of the statement page calls (`statement_extract` in `llm_calls`).

A PDF that needs a password stops at preprocessing: it is reported as locked, to be replaced by an
unlocked copy. The report (`<reports>/statements-<timestamp>.md`) holds sample names and numbers
only, never document values. Real AI calls: they cost money.
"""

import datetime as dt
import os
import time
import uuid
from collections import Counter
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.config import Stage, get_settings
from app.db import get_sessionmaker, user_session
from app.documents.kinds import UserKind
from app.documents.service import IncomingFile, upload_documents
from app.evaluation.report import DASH, pct, usd
from app.evaluation.runner import STAGE_PLANS, create_eval_user, run_stages, stage_driver
from app.evaluation.samples import Sample, find_samples
from app.models import Document, DocumentStatus, LLMCall, Statement, Transaction
from app.statements.extract import FROM_TEXT, FROM_TEXT_THEN_IMAGE
from app.storage import Storage, get_storage

SET_FOLDER = "statements"
WAYS: tuple[str, ...] = ("image", "text")
LOCKED = "locked"
_SETTING = "STATEMENT_TEXT_FIRST"


@dataclass(frozen=True)
class RowKey:
    """What a row is matched on."""

    date: dt.date | None
    amount: Decimal
    direction: str
    balance: Decimal | None


@dataclass
class WayResult:
    sample_id: str
    way: str  # image or text
    status: str | None = None
    error: str | None = None
    pages: int = 0
    from_text: int = 0
    text_then_image: int = 0
    rows_found: int = 0
    rows_expected: int | None = None  # None: the sample has no label
    rows_right: int | None = None
    checks: Counter[str] = field(default_factory=Counter)  # statements by check status
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Decimal = Decimal(0)
    seconds: float = 0.0

    @property
    def locked(self) -> bool:
        return self.status == LOCKED

    @property
    def extra_rows(self) -> int | None:
        return None if self.rows_right is None else self.rows_found - self.rows_right

    @property
    def row_accuracy(self) -> float | None:
        if not self.rows_expected or self.rows_right is None:
            return None
        return self.rows_right / self.rows_expected

    @property
    def checks_passed(self) -> bool | None:
        """True when no statement read failed a check and one passed; None when none ran."""
        if self.checks["failed"]:
            return False
        return True if self.checks["ok"] else None

    def per_page(self, value: Decimal | int) -> Decimal | None:
        return Decimal(value) / self.pages if self.pages else None


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value).replace(",", ""))
    except InvalidOperation:
        return None


def _date(value: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def expected_rows(label: dict[str, Any]) -> list[RowKey]:
    """The labelled transactions (`extraction.transactions`) as row keys. A row without a debit
    or a credit (the template's blank row) is left out."""
    rows: list[RowKey] = []
    for row in (label.get("extraction") or {}).get("transactions") or []:
        debit, credit = _decimal(row.get("debit")), _decimal(row.get("credit"))
        amount, direction = (debit, "debit") if debit else (credit, "credit")
        if amount:
            rows.append(
                RowKey(_date(row.get("date")), amount, direction, _decimal(row.get("balance")))
            )
    return rows


def rows_right(found: Sequence[RowKey], expected: Sequence[RowKey]) -> int:
    """How many expected rows a read row matches: same date, amount and direction, and the same
    balance when the label gives one. Each read row matches one expected row at most."""
    left = list(found)
    right = 0
    for want in expected:
        for index, got in enumerate(left):
            if (got.date, got.amount, got.direction) != (want.date, want.amount, want.direction):
                continue
            if want.balance is not None and got.balance != want.balance:
                continue
            del left[index]
            right += 1
            break
    return right


def _store(sample: Sample, user_id: uuid.UUID, storage: Storage) -> uuid.UUID:
    """Upload the sample as a statement (no triage call); returns its document ID."""
    with ExitStack() as stack:
        files = [
            IncomingFile(path.name, stack.enter_context(path.open("rb"))) for path in sample.files
        ]
        with user_session(user_id) as db:
            result = upload_documents(
                db, storage, user_id, files, combine=len(files) > 1, user_kind=UserKind.STATEMENT
            )
    stored = {r.document_id for r in result.results if r.document_id is not None}
    if len(stored) != 1:
        raise RuntimeError(f"{sample.id} was stored as {len(stored)} documents, expected one")
    return stored.pop()


def _collect(result: WayResult, user_id: uuid.UUID, document_id: uuid.UUID, label: Any) -> None:
    with user_session(user_id) as db:
        document = db.scalar(select(Document).where(Document.id == document_id))
        if document is None:
            return
        if result.error is None:
            result.status = (
                LOCKED if document.status == DocumentStatus.PASSWORD_NEEDED else document.status
            )
        statements = list(db.scalars(select(Statement).where(Statement.document_id == document_id)))
        pages = [p for s in statements for p in (s.pages or [])]
        result.pages = len(pages)
        result.from_text = sum(1 for p in pages if p.get("read_from") == FROM_TEXT)
        result.text_then_image = sum(1 for p in pages if p.get("read_from") == FROM_TEXT_THEN_IMAGE)
        result.checks = Counter(s.check_status or "none" for s in statements)
        found = [
            RowKey(t.txn_date, t.amount, t.direction, t.balance_after)
            for t in db.scalars(
                select(Transaction).where(Transaction.statement_id.in_([s.id for s in statements]))
            )
        ]
        result.rows_found = len(found)
        if isinstance(label, dict):
            expected = expected_rows(label)
            result.rows_expected = len(expected)
            result.rows_right = rows_right(found, expected)
        calls = list(
            db.scalars(
                select(LLMCall).where(
                    LLMCall.document_id == document_id,
                    LLMCall.stage == Stage.STATEMENT_EXTRACT.value,
                )
            )
        )
    result.calls = len(calls)
    result.input_tokens = sum(c.input_tokens or 0 for c in calls)
    result.output_tokens = sum(c.output_tokens or 0 for c in calls)
    result.cost_usd = sum((c.cost_usd or Decimal(0) for c in calls), Decimal(0))


def set_text_first(on: bool) -> None:
    os.environ[_SETTING] = "true" if on else "false"
    get_settings.cache_clear()


def run_way(
    samples: Sequence[Sample], way: str, *, storage: Storage | None = None
) -> list[WayResult]:
    """Read every sample one way, as a new eval user. Never raises for a sample's error."""
    storage = storage or get_storage()
    set_text_first(way == "text")
    with get_sessionmaker()() as db:
        user_id = create_eval_user(db)
    results: list[WayResult] = []
    with stage_driver():
        for number, sample in enumerate(samples, start=1):
            result = WayResult(sample.id, way)
            started = time.monotonic()
            document_id: uuid.UUID | None = None
            try:
                document_id = _store(sample, user_id, storage)
                run_stages(user_id, document_id, STAGE_PLANS["extract"])
            except Exception as exc:  # noqa: BLE001 - recorded per sample; the run goes on
                result.error = type(exc).__name__
                result.status = "failed"
            if document_id is not None:
                _collect(result, user_id, document_id, sample.expected())
            result.seconds = time.monotonic() - started
            results.append(result)
            print(
                f"  [{number}/{len(samples)}] {sample.id} ({way}): {result.status or '-'}"
                f"{f' ({result.error})' if result.error else ''} in {result.seconds:.1f}s",
                flush=True,
            )
    return results


# --- Report ---


def _checks(result: WayResult) -> str:
    if not result.checks:
        return DASH
    return ", ".join(f"{n} {status}" for status, n in sorted(result.checks.items()))


def _per_page(value: Decimal | None, places: int = 0) -> str:
    return DASH if value is None else f"{value:.{places}f}"


def _row(result: WayResult) -> list[str]:
    tokens = result.per_page(result.input_tokens + result.output_tokens)
    right = DASH if result.rows_right is None else f"{result.rows_right}/{result.rows_expected}"
    return [
        result.sample_id,
        result.way,
        result.status or DASH,
        str(result.pages),
        f"{result.from_text} / {result.text_then_image}",
        str(result.rows_found),
        right,
        DASH if result.extra_rows is None else str(result.extra_rows),
        _checks(result),
        _per_page(tokens),
        usd(result.per_page(result.cost_usd)),
    ]


HEADER = [
    "Sample",
    "Way",
    "Status",
    "Pages",
    "From text / again from image",
    "Rows found",
    "Rows right",
    "Extra rows",
    "Checks",
    "Tokens per page",
    "USD per page",
]


@dataclass(frozen=True)
class Verdict:
    compared: int  # samples read both ways, not locked
    as_accurate: bool | None  # None: nothing to compare
    reasons: tuple[str, ...]  # sample IDs where text-first did worse, and how


def verdict(results: Sequence[WayResult]) -> Verdict:
    """Is text-first at least as accurate as the images on every sample read both ways: as many
    rows right (labelled samples), no more extra rows, and its checks not worse?"""
    by_sample: dict[str, dict[str, WayResult]] = {}
    for result in results:
        by_sample.setdefault(result.sample_id, {})[result.way] = result
    reasons: list[str] = []
    compared = 0
    for sample_id, ways in sorted(by_sample.items()):
        image, text = ways.get("image"), ways.get("text")
        if image is None or text is None or image.locked or text.locked:
            continue
        compared += 1
        if image.rows_right is not None and (text.rows_right or 0) < image.rows_right:
            reasons.append(f"{sample_id}: fewer rows right")
        if (text.extra_rows or 0) > (image.extra_rows or 0):
            reasons.append(f"{sample_id}: more extra rows")
        if image.checks_passed and not text.checks_passed:
            reasons.append(f"{sample_id}: balance checks failed")
        if text.status != image.status:
            reasons.append(f"{sample_id}: ended {text.status}, not {image.status}")
    if not compared:
        return Verdict(0, None, ())
    return Verdict(compared, not reasons, tuple(reasons))


def _totals(results: Sequence[WayResult], way: str) -> list[str]:
    mine = [r for r in results if r.way == way and not r.locked]
    pages = sum(r.pages for r in mine)
    tokens = sum(r.input_tokens + r.output_tokens for r in mine)
    cost = sum((r.cost_usd for r in mine), Decimal(0))
    labelled = [r for r in mine if r.rows_expected]
    right = sum(r.rows_right or 0 for r in labelled)
    expected = sum(r.rows_expected or 0 for r in labelled)
    return [
        way,
        str(pages),
        pct(right / expected) if expected else DASH,
        str(sum(1 for r in mine if r.checks_passed)),
        _per_page(Decimal(tokens) / pages if pages else None),
        usd(cost / pages if pages else None),
        f"{sum(r.seconds for r in mine):.0f}s",
    ]


def markdown(started: str, results: Sequence[WayResult], seconds: float) -> str:
    def table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
        return [
            "| " + " | ".join(header) + " |",
            "|" + "|".join("---" for _ in header) + "|",
            *("| " + " | ".join(r) + " |" for r in rows),
        ]

    result = verdict(results)
    if result.as_accurate is None:
        conclusion = "Nothing to compare: no sample was read both ways (see locked samples below)."
    elif result.as_accurate:
        conclusion = (
            f"Text-first is at least as accurate on all {result.compared} samples: "
            "`STATEMENT_TEXT_FIRST=true` can be the default."
        )
    else:
        conclusion = "Text-first did worse: keep `STATEMENT_TEXT_FIRST=false`.\n\n" + "\n".join(
            f"- {reason}" for reason in result.reasons
        )
    locked = sorted({r.sample_id for r in results if r.locked})
    lines = [
        f"# Statements: images against text first ({started} UTC)",
        "",
        conclusion,
        "",
        "## By way",
        "",
        *table(
            [
                "Way",
                "Pages",
                "Rows right",
                "Statements passing checks",
                "Tokens per page",
                "USD per page",
                "Time",
            ],
            [_totals(results, way) for way in WAYS],
        ),
        "",
        "## By sample",
        "",
        *table(HEADER, [_row(r) for r in results]),
        "",
    ]
    if locked:
        lines += [
            "## Locked",
            "",
            "These need a password: add an unlocked copy of each (evals/README.md).",
            "",
            *(f"- {sample_id}" for sample_id in locked),
            "",
        ]
    lines.append(f"Run time: {seconds:.0f}s.")
    return "\n".join(lines) + "\n"


def write(folder: Path, stamp: str, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"statements-{stamp}.md"
    path.write_text(text, encoding="utf-8")
    return path


def find(root: Path, set_name: str | None) -> list[Sample]:
    """The statement samples: `<root>/statements/<bank>/<sample>/`, or only `<bank>`'s."""
    folder = root / SET_FOLDER
    if not folder.is_dir():
        return []
    samples = find_samples(folder, set_name)
    return [Sample(f"{SET_FOLDER}/{s.set}", s.name, s.folder, s.files) for s in samples]

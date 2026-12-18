"""Eval reports: scores only, never values from documents (§17).

What a report may hold: set and sample folder names, field names, our own status and stage names,
counts, ratios, costs, latencies, model and prompt-version names, and error class names. Nothing
from an `Outcome`'s `triage` or `extraction`.

`table()` is the per-set table printed at the end of a run. `markdown()` is the full report saved
as `evals/reports/<timestamp>.md`, and `as_json()` the same numbers for tools (`.json` reports are
git-ignored).
"""

import dataclasses
import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.evaluation.metrics import SampleScore, Summary

DASH = "-"


@dataclass(frozen=True)
class RunInfo:
    started: str  # UTC, e.g. 2026-12-18 10:42:03
    stage: str
    provider: str  # "configured" or the provider asked for
    models: tuple[str, ...]  # "triage: claude claude-haiku", … from the calls made
    prompt_versions: tuple[str, ...]
    samples: int  # scored
    unlabelled: int  # skipped: no expected.json
    seconds: float


def pct(value: float | None) -> str:
    return DASH if value is None else f"{value * 100:.1f}%"


def usd(value: Decimal | None, places: int = 4) -> str:
    return DASH if value is None else f"{value:.{places}f}"


def secs(ms: float | None) -> str:
    return DASH if ms is None else f"{ms / 1000:.1f}"


_COLUMNS = (
    "Set",
    "Samples",
    "Errors",
    "Status",
    "Triage",
    "NAB P",
    "NAB R",
    "Fields",
    "Lines F1",
    "Cost/doc USD",
    "Latency p50 s",
    "Latency p90 s",
    "Cost USD",
)


def _row(s: Summary) -> list[str]:
    cost = usd(s.cost_usd)
    if s.unpriced_calls:
        cost += f" ({s.unpriced_calls} unpriced)"
    return [
        s.name,
        str(s.samples),
        str(s.errors),
        pct(s.status_acc),
        pct(s.triage_acc),
        pct(s.nab_precision),
        pct(s.nab_recall),
        pct(s.field_acc),
        pct(s.line_f1),
        usd(s.cost_usd_per_doc),
        secs(s.latency_ms_median),
        secs(s.latency_ms_p90),
        cost,
    ]


def table(sets: Sequence[Summary], total: Summary) -> str:
    """The per-set table as aligned plain text, with a line for every sample at the end."""
    rows = [list(_COLUMNS)] + [_row(s) for s in sets] + [_row(total)]
    widths = [max(len(r[i]) for r in rows) for i in range(len(_COLUMNS))]
    lines = ["  ".join(cell.ljust(w) for cell, w in zip(r, widths, strict=True)) for r in rows]
    lines.insert(1, "  ".join("-" * w for w in widths))
    lines.insert(len(lines) - 1, "  ".join("-" * w for w in widths))
    footer = (
        f"Total cost: USD {usd(total.cost_usd)} / AED {usd(total.cost_aed)}"
        f" over {total.calls} AI calls"
    )
    return "\n".join([*lines, "", footer])


def _md_table(header: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    return [
        "| " + " | ".join(header) + " |",
        "|" + "|".join("---" for _ in header) + "|",
        *("| " + " | ".join(r) + " |" for r in rows),
    ]


def _by_name_table(sets: Sequence[Summary], total: Summary, attr: str) -> list[str]:
    names = sorted(getattr(total, attr))
    if not names:
        return ["No labelled fields scored."]
    rows = [
        [f"`{name}`", *(pct(getattr(s, attr).get(name)) for s in [*sets, total])] for name in names
    ]
    return _md_table(["Field", *(s.name for s in sets), "all"], rows)


def _ok(value: bool | None) -> str:
    return DASH if value is None else ("yes" if value else "no")


def _sample_rows(scores: Sequence[SampleScore]) -> list[list[str]]:
    rows = []
    for s in scores:
        lines = (
            DASH if s.lines is None else f"{s.lines.matched}/{s.lines.expected}/{s.lines.predicted}"
        )
        rows.append(
            [
                s.sample_id,
                f"{s.status or DASH} ({s.expected_status or DASH})",
                _ok(s.triage_ok),
                ", ".join(f"`{n}`" for n in s.wrong_triage) or DASH,
                ", ".join(f"`{n}`" for n in s.wrong_fields) or DASH,
                lines,
                usd(s.cost_usd),
                secs(s.latency_ms if s.calls else None),
                s.error or DASH,
            ]
        )
    return rows


def markdown(
    info: RunInfo, sets: Sequence[Summary], total: Summary, scores: Sequence[SampleScore]
) -> str:
    out = [
        f"# Eval report {info.started} UTC",
        "",
        "Scores only: no values from documents. Sample names are folder names.",
        "",
        f"- Stage: `{info.stage}`",
        f"- Provider: {info.provider}",
        f"- Models: {', '.join(info.models) or DASH}",
        f"- Prompts: {', '.join(info.prompt_versions) or DASH}",
        f"- Samples scored: {info.samples}; skipped without `expected.json`: {info.unlabelled}",
        f"- Run time: {info.seconds:.0f} s",
        "",
        "## Per set",
        "",
        *_md_table(_COLUMNS, [_row(s) for s in [*sets, total]]),
        "",
        f"Total cost: USD {usd(total.cost_usd)} / AED {usd(total.cost_aed)} over {total.calls} "
        "AI calls.",
        "",
        "- **Status**: final status equals `expected_status` (stage `all` only).",
        "- **Triage**: `doc_kind` right. **NAB P/R**: not-a-bill precision and recall.",
        "- **Fields**: labelled extraction fields right (exact; amounts ±0.01; merchant fuzzy).",
        "- **Lines F1**: line items matched one to one (description fuzzy, total ±0.01).",
        "- **Latency**: time spent in AI calls per document.",
        "",
        "## Field accuracy",
        "",
        *_by_name_table(sets, total, "field_acc_by_name"),
        "",
        "## Triage field accuracy",
        "",
        *_by_name_table(sets, total, "triage_acc_by_name"),
        "",
        "## Line items",
        "",
        *_md_table(
            ["Set", "Precision", "Recall", "F1"],
            [
                [s.name, pct(s.line_precision), pct(s.line_recall), pct(s.line_f1)]
                for s in [*sets, total]
            ],
        ),
        "",
        "## Statements",
        "",
        "Transaction recall and precision and the balance check: n/a until M6.",
        "",
        "## Samples",
        "",
        "Status is final (expected). Lines are matched/expected/returned. Wrong fields are names "
        "only.",
        "",
        *_md_table(
            [
                "Sample",
                "Status",
                "Triage",
                "Wrong triage fields",
                "Wrong fields",
                "Lines",
                "Cost USD",
                "AI s",
                "Error",
            ],
            _sample_rows(scores),
        ),
        "",
    ]
    return "\n".join(out)


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value


def as_json(
    info: RunInfo, sets: Sequence[Summary], total: Summary, scores: Sequence[SampleScore]
) -> str:
    data = {
        "run": dataclasses.asdict(info),
        "sets": [dataclasses.asdict(s) for s in sets],
        "all": dataclasses.asdict(total),
        "samples": [{**dataclasses.asdict(s), "wrong_fields": s.wrong_fields} for s in scores],
    }
    return json.dumps(_plain(data), indent=2)


def write(
    folder: Path,
    stamp: str,
    info: RunInfo,
    sets: Sequence[Summary],
    total: Summary,
    scores: Sequence[SampleScore],
) -> Path:
    """Write `<stamp>.md` and `<stamp>.json` in `folder`; returns the Markdown file's path."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{stamp}.md"
    path.write_text(markdown(info, sets, total, scores), encoding="utf-8")
    (folder / f"{stamp}.json").write_text(as_json(info, sets, total, scores), encoding="utf-8")
    return path

"""The single summary report of `make eval-all` (S-33.1, §17): every labelled sample of every set,
run through every stage, scored in one place.

It holds what `report.markdown` holds, plus two views:

- **By stage:** triage (doc kind, not-a-bill precision and recall), extract (fields, line items)
  and validate (final status), each with its AI calls, cost and latency.
- **By type:** the type version each sample was extracted with (`amazon.in.tax_invoice v2`), so a
  type's accuracy can be read next to the version that produced it.

Written as `evals/reports/all-<timestamp>.md` and `.json`. Scores only: the same rules as
`report` (no values from documents).
"""

import dataclasses
import json
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from app.evaluation import report
from app.evaluation.metrics import SampleScore, Summary
from app.evaluation.report import DASH, RunInfo, pct, secs, usd

STAGES = ("triage", "extract", "validate")
STATEMENTS_NOTE = (
    "Statements (transaction recall and precision, balance check) aren't scored by `make eval` yet."
)


@dataclass(frozen=True)
class StageRow:
    """One pipeline stage across every sample."""

    stage: str
    samples: int  # samples the stage was scored on
    metrics: str  # e.g. "Fields 96.2% · Lines F1 91.0%"
    calls: int
    cost_usd: Decimal
    cost_usd_per_doc: Decimal | None
    latency_ms_median: float | None


def _usage_of(stage: str, scores: Sequence[SampleScore]) -> tuple[int, Decimal, list[int]]:
    calls, cost, latencies = 0, Decimal(0), []
    for s in scores:
        usage = s.stage_usage.get(stage)
        if usage is None or not usage.calls:
            continue
        calls += usage.calls
        cost += usage.cost_usd
        latencies.append(usage.latency_ms)
    return calls, cost, latencies


def stage_rows(total: Summary, scores: Sequence[SampleScore]) -> list[StageRow]:
    scored = {
        "triage": sum(1 for s in scores if s.triage_ok is not None),
        "extract": sum(1 for s in scores if s.fields),
        "validate": sum(1 for s in scores if s.status_ok is not None),
    }
    metrics = {
        "triage": f"Doc kind {pct(total.triage_acc)} · NAB P {pct(total.nab_precision)} / "
        f"R {pct(total.nab_recall)}",
        "extract": f"Fields {pct(total.field_acc)} · Lines F1 {pct(total.line_f1)}",
        "validate": f"Final status {pct(total.status_acc)}",
    }
    rows = []
    for stage in STAGES:
        calls, cost, latencies = _usage_of(stage, scores)
        rows.append(
            StageRow(
                stage=stage,
                samples=scored[stage],
                metrics=metrics[stage],
                calls=calls,
                cost_usd=cost,
                cost_usd_per_doc=(cost / len(latencies)).quantize(Decimal("0.000001"))
                if latencies
                else None,
                latency_ms_median=statistics.median(latencies) if latencies else None,
            )
        )
    return rows


def _stage_table(rows: Sequence[StageRow]) -> list[str]:
    return report._md_table(
        ["Stage", "Samples", "Scores", "AI calls", "Cost USD", "Cost/doc USD", "Latency p50 s"],
        [
            [
                r.stage,
                str(r.samples),
                r.metrics,
                str(r.calls),
                usd(r.cost_usd),
                usd(r.cost_usd_per_doc),
                secs(r.latency_ms_median) if r.calls else DASH,
            ]
            for r in rows
        ],
    )


def _summary_table(first: str, groups: Sequence[Summary], total: Summary) -> list[str]:
    return report._md_table(
        [first, *report._COLUMNS[1:]], [report._row(s) for s in [*groups, total]]
    )


def markdown(
    info: RunInfo,
    sets: Sequence[Summary],
    types: Sequence[Summary],
    total: Summary,
    scores: Sequence[SampleScore],
) -> str:
    out = [
        f"# Eval summary {info.started} UTC",
        "",
        "Every labelled sample of every set, through every stage. Scores only: no values from "
        "documents. Sample names are folder names.",
        "",
        f"- Provider: {info.provider}",
        f"- Models: {', '.join(info.models) or DASH}",
        f"- Prompts: {', '.join(info.prompt_versions) or DASH}",
        f"- Samples scored: {info.samples}; skipped without `expected.json`: {info.unlabelled}",
        f"- Errors: {total.errors}",
        f"- Run time: {info.seconds:.0f} s",
        "",
        "## Overall",
        "",
        f"Fields {pct(total.field_acc)} · Lines F1 {pct(total.line_f1)} · Doc kind "
        f"{pct(total.triage_acc)} · Final status {pct(total.status_acc)} · Cost USD "
        f"{usd(total.cost_usd)} / AED {usd(total.cost_aed)} over {total.calls} AI calls.",
        "",
        "## By stage",
        "",
        *_stage_table(stage_rows(total, scores)),
        "",
        STATEMENTS_NOTE,
        "",
        "## By type",
        "",
        "The type version each sample was extracted with. Samples with no invoice (not a bill, "
        "unclear, failed) are under “(no type)”.",
        "",
        *_summary_table("Type", types, total),
        "",
        "### Field accuracy by type",
        "",
        *report._by_name_table(types, total, "field_acc_by_name"),
        "",
        "## By set",
        "",
        *_summary_table("Set", sets, total),
        "",
        "## Samples",
        "",
        "Status is final (expected). Lines are matched/expected/returned. Wrong fields are names "
        "only.",
        "",
        *report._md_table(
            ["Sample", "Type", "Status", "Wrong fields", "Lines", "Cost USD", "Error"],
            [
                [row[0], s.type or DASH, row[1], row[4], row[5], row[6], row[8]]
                for s, row in zip(scores, report._sample_rows(scores), strict=True)
            ],
        ),
        "",
    ]
    return "\n".join(out)


def as_json(
    info: RunInfo,
    sets: Sequence[Summary],
    types: Sequence[Summary],
    total: Summary,
    scores: Sequence[SampleScore],
) -> str:
    data = {
        "run": dataclasses.asdict(info),
        "all": dataclasses.asdict(total),
        "stages": [dataclasses.asdict(r) for r in stage_rows(total, scores)],
        "types": [dataclasses.asdict(s) for s in types],
        "sets": [dataclasses.asdict(s) for s in sets],
        "samples": [{**dataclasses.asdict(s), "wrong_fields": s.wrong_fields} for s in scores],
    }
    return json.dumps(report._plain(data), indent=2)


def write(
    folder: Path,
    stamp: str,
    info: RunInfo,
    sets: Sequence[Summary],
    types: Sequence[Summary],
    total: Summary,
    scores: Sequence[SampleScore],
) -> Path:
    """Write `all-<stamp>.md` and `all-<stamp>.json` in `folder`; returns the Markdown path."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"all-{stamp}.md"
    path.write_text(markdown(info, sets, types, total, scores), encoding="utf-8")
    (folder / f"all-{stamp}.json").write_text(
        as_json(info, sets, types, total, scores), encoding="utf-8"
    )
    return path

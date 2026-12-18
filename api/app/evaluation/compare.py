"""Claude against GPT on the same samples (S-9.2, §14).

`make eval-compare` runs the labelled samples once per provider, with every AI stage pinned to
that provider and no fallback (`runner.use_provider`). Each provider runs end to end, so its
extraction works on its own triage, as it would if `.env` named that provider for both stages.

Per stage the report sets the providers side by side:

- **triage**: `doc_kind` accuracy (the headline), all labelled triage fields, not-a-bill
  precision and recall.
- **extract**: labelled field accuracy (the headline) and line-item F1.
- For both: documents that reached the stage, AI calls, cost per document, and the stage's AI
  latency per document (p50, p90), from the `llm_calls` rows of that stage only.

**Suggested setting**: the provider whose headline accuracy is more than `ACCURACY_MARGIN` higher
wins. Within the margin, the cheaper one wins; if either side has unpriced calls, the faster one
wins. The other provider is suggested as the fallback.

Like every eval report this holds scores only, never values from documents.
"""

import dataclasses
import json
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.evaluation.metrics import Outcome, SampleScore, Summary, _percentile, summarise_sets
from app.evaluation.report import DASH, _md_table, _plain, pct, secs, usd

ACCURACY_MARGIN = 0.02  # two points: smaller gaps are noise on a few dozen samples
# AI stage → (headline metric's name, Summary attribute) and the extra columns shown.
HEADLINES: dict[str, tuple[str, str]] = {
    "triage": ("doc kind accuracy", "triage_acc"),
    "extract": ("field accuracy", "field_acc"),
}
DETAILS: dict[str, tuple[tuple[str, str], ...]] = {
    "triage": (
        ("Triage fields", "triage_fields_acc"),
        ("NAB P", "nab_precision"),
        ("NAB R", "nab_recall"),
    ),
    "extract": (("Lines F1", "line_f1"),),
}


@dataclass(frozen=True)
class ProviderRun:
    """One provider's run over the samples."""

    provider: str
    outcomes: Sequence[Outcome]
    scores: Sequence[SampleScore]
    seconds: float


@dataclass(frozen=True)
class StageSide:
    """One provider at one stage."""

    provider: str
    models: tuple[str, ...]  # deployments that answered at this stage
    documents: int  # documents with at least one call at this stage
    errors: int  # samples whose run broke
    accuracy: float | None  # the stage's headline metric
    details: dict[str, float | None]
    calls: int
    unpriced_calls: int
    cost_usd: Decimal
    cost_usd_per_doc: Decimal | None
    latency_ms_median: float | None
    latency_ms_p90: float | None


@dataclass(frozen=True)
class Suggestion:
    provider: str | None
    fallback: str | None
    reason: str


@dataclass(frozen=True)
class StageComparison:
    stage: str
    metric: str
    sides: tuple[StageSide, ...]
    suggestion: Suggestion


def _triage_fields_acc(scores: Sequence[SampleScore]) -> float | None:
    hits = [ok for s in scores for ok in s.triage_fields.values()]
    return sum(hits) / len(hits) if hits else None


def stage_side(stage: str, run: ProviderRun) -> StageSide:
    """Score one provider at one stage."""
    _, total = summarise_sets(run.scores)
    usages = [o.stage_usage[stage] for o in run.outcomes if stage in o.stage_usage]
    latencies = [u.latency_ms for u in usages]
    calls = sum(u.calls for u in usages)
    cost = sum((u.cost_usd for u in usages), Decimal(0))
    values: dict[str, float | None] = {
        **{k: v for k, v in dataclasses.asdict(total).items() if isinstance(v, float | None)},
        "triage_fields_acc": _triage_fields_acc(run.scores),
    }
    prefix = f"{stage}: "
    return StageSide(
        provider=run.provider,
        models=tuple(
            sorted(
                {
                    m.removeprefix(prefix)
                    for o in run.outcomes
                    for m in o.models
                    if m.startswith(prefix)
                }
            )
        ),
        documents=len(usages),
        errors=total.errors,
        accuracy=values[HEADLINES[stage][1]],
        details={label: values[attr] for label, attr in DETAILS[stage]},
        calls=calls,
        unpriced_calls=calls - sum(u.priced_calls for u in usages),
        cost_usd=cost,
        cost_usd_per_doc=(cost / len(usages)).quantize(Decimal("0.000001")) if usages else None,
        latency_ms_median=statistics.median(latencies) if latencies else None,
        latency_ms_p90=_percentile(latencies, 0.9),
    )


def suggest(sides: Sequence[StageSide]) -> Suggestion:
    """Pick a provider for the stage; see the module's docstring for the rule."""
    scored = sorted(
        (s for s in sides if s.accuracy is not None),
        key=lambda s: s.accuracy or 0.0,
        reverse=True,
    )
    if not scored:
        return Suggestion(
            None, None, "no labelled sample scored at this stage: keep the current setting"
        )

    def other(winner: StageSide) -> str | None:
        rest = [s.provider for s in sides if s.provider != winner.provider]
        return rest[0] if rest else None

    best = scored[0]
    if len(scored) == 1:
        return Suggestion(best.provider, other(best), "the only provider with scored samples")
    second = scored[1]
    gap = (best.accuracy or 0.0) - (second.accuracy or 0.0)
    if gap > ACCURACY_MARGIN:
        return Suggestion(
            best.provider,
            other(best),
            f"more accurate: {pct(best.accuracy)} against {pct(second.accuracy)}",
        )
    close = f"accuracy within {ACCURACY_MARGIN * 100:.0f} points"
    priced = all(s.unpriced_calls == 0 and s.cost_usd_per_doc is not None for s in (best, second))
    if priced and best.cost_usd_per_doc != second.cost_usd_per_doc:
        cheap = min((best, second), key=lambda s: s.cost_usd_per_doc or Decimal(0))
        dear = second if cheap is best else best
        return Suggestion(
            cheap.provider,
            other(cheap),
            f"{close}; cheaper: USD {usd(cheap.cost_usd_per_doc, 6)} against "
            f"{usd(dear.cost_usd_per_doc, 6)} per document",
        )
    timed = [s for s in (best, second) if s.latency_ms_median is not None]
    if len(timed) == 2 and timed[0].latency_ms_median != timed[1].latency_ms_median:
        fast = min(timed, key=lambda s: s.latency_ms_median or 0.0)
        slow = timed[1] if fast is timed[0] else timed[0]
        why = "cost unknown, some calls unpriced" if not priced else "same cost"
        return Suggestion(
            fast.provider,
            other(fast),
            f"{close}; {why}; faster: {secs(fast.latency_ms_median)} s against "
            f"{secs(slow.latency_ms_median)} s per document",
        )
    return Suggestion(best.provider, other(best), f"{close}; no cost or speed difference")


def compare(runs: Sequence[ProviderRun], stages: Sequence[str]) -> list[StageComparison]:
    """One comparison per AI stage that the run reached (`triage`, then `extract`)."""
    result = []
    for stage in HEADLINES:
        if stage not in stages:
            continue
        sides = tuple(stage_side(stage, run) for run in runs)
        result.append(StageComparison(stage, HEADLINES[stage][0], sides, suggest(sides)))
    return result


def env_lines(comparisons: Sequence[StageComparison]) -> list[str]:
    """The suggested settings as `.env` lines."""
    lines = []
    for c in comparisons:
        if c.suggestion.provider is None:
            continue
        lines.append(f"LLM_{c.stage.upper()}_PROVIDER={c.suggestion.provider}")
        lines.append(f"LLM_{c.stage.upper()}_FALLBACK_PROVIDER={c.suggestion.fallback or ''}")
    return lines


# --- report ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class CompareInfo:
    started: str  # UTC
    stage: str  # how far each run went: triage, extract or all
    samples: int
    unlabelled: int
    prompt_versions: tuple[str, ...]


def _stage_table(c: StageComparison) -> list[str]:
    detail_labels = [label for label, _ in DETAILS[c.stage]]
    header = [
        "Provider",
        "Models",
        "Docs",
        "Errors",
        c.metric[:1].upper() + c.metric[1:],
        *detail_labels,
        "Calls",
        "Cost/doc USD",
        "Latency p50 s",
        "Latency p90 s",
    ]
    rows = []
    for s in c.sides:
        cost = usd(s.cost_usd_per_doc, 6)
        if s.unpriced_calls:
            cost += f" ({s.unpriced_calls} unpriced)"
        rows.append(
            [
                f"**{s.provider}**" if s.provider == c.suggestion.provider else s.provider,
                ", ".join(s.models) or DASH,
                str(s.documents),
                str(s.errors),
                pct(s.accuracy),
                *(pct(s.details[label]) for label in detail_labels),
                str(s.calls),
                cost,
                secs(s.latency_ms_median),
                secs(s.latency_ms_p90),
            ]
        )
    return _md_table(header, rows)


def _per_set_table(
    runs: Sequence[ProviderRun], comparisons: Sequence[StageComparison]
) -> list[str]:
    summaries: dict[str, dict[str, Summary]] = {}
    for run in runs:
        sets, total = summarise_sets(run.scores)
        summaries[run.provider] = {s.name: s for s in [*sets, total]}
    names = [*sorted({n for by_set in summaries.values() for n in by_set if n != "all"}), "all"]
    header = ["Set"]
    columns: list[tuple[str, str]] = []
    for c in comparisons:
        for run in runs:
            header.append(f"{c.stage} {run.provider}")
            columns.append((run.provider, HEADLINES[c.stage][1]))
    rows = [
        [name, *(pct(getattr(summaries[p].get(name), attr, None)) for p, attr in columns)]
        for name in names
    ]
    return _md_table(header, rows)


def markdown(
    info: CompareInfo, runs: Sequence[ProviderRun], comparisons: Sequence[StageComparison]
) -> str:
    out = [
        f"# Provider comparison {info.started} UTC",
        "",
        "Scores only: no values from documents. Sample names are folder names.",
        "",
        f"- Stage: `{info.stage}`",
        f"- Providers: {', '.join(r.provider for r in runs)}; each pinned for every AI stage, no "
        "fallback. Each runs end to end, so its extraction follows its own triage.",
        f"- Prompts: {', '.join(info.prompt_versions) or DASH}",
        f"- Samples scored: {info.samples} per provider; skipped without `expected.json`: "
        f"{info.unlabelled}",
        f"- Run time: {', '.join(f'{r.provider} {r.seconds:.0f} s' for r in runs)}",
        "",
        "## Suggested setting",
        "",
        *_md_table(
            ["Stage", "Provider", "Fallback", "Why"],
            [
                [
                    c.stage,
                    c.suggestion.provider or DASH,
                    c.suggestion.fallback or DASH,
                    c.suggestion.reason,
                ]
                for c in comparisons
            ],
        ),
        "",
    ]
    lines = env_lines(comparisons)
    if lines:
        out += ["In `.env`:", "", "```sh", *lines, "```", ""]
    out += [
        f"Rule: higher accuracy wins by more than {ACCURACY_MARGIN * 100:.0f} points; within that, "
        "the cheaper per document, or the faster if any call is unpriced. More labelled samples "
        "make the gap more reliable.",
        "",
    ]
    for c in comparisons:
        out += [f"## {c.stage.capitalize()}", "", *_stage_table(c), ""]
    out += [
        "- **Docs**: documents with at least one AI call at this stage.",
        "- **Cost/doc** and **Latency**: this stage's calls only, per document that reached it.",
        "- Accuracy is end to end: a sample the provider's triage stopped counts as wrong at "
        "extraction.",
        "",
        "## Per set",
        "",
        *_per_set_table(runs, comparisons),
        "",
    ]
    return "\n".join(out)


def as_json(
    info: CompareInfo, runs: Sequence[ProviderRun], comparisons: Sequence[StageComparison]
) -> str:
    data: dict[str, Any] = {
        "run": dataclasses.asdict(info),
        "providers": [{"provider": r.provider, "seconds": r.seconds} for r in runs],
        "stages": [dataclasses.asdict(c) for c in comparisons],
        "env": env_lines(comparisons),
    }
    return json.dumps(_plain(data), indent=2)


def write(
    folder: Path,
    stamp: str,
    info: CompareInfo,
    runs: Sequence[ProviderRun],
    comparisons: Sequence[StageComparison],
) -> Path:
    """Write `compare-<stamp>.md` and `.json` in `folder`; returns the Markdown file's path."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"compare-{stamp}.md"
    path.write_text(markdown(info, runs, comparisons), encoding="utf-8")
    (folder / f"compare-{stamp}.json").write_text(
        as_json(info, runs, comparisons), encoding="utf-8"
    )
    return path


def table(comparisons: Sequence[StageComparison]) -> str:
    """A short console summary: per stage, each provider's headline, cost and latency."""
    lines = []
    for c in comparisons:
        lines.append(f"{c.stage} ({c.metric}):")
        for s in c.sides:
            mark = "*" if s.provider == c.suggestion.provider else " "
            lines.append(
                f" {mark} {s.provider:<7} {pct(s.accuracy):>6}"
                f"  USD {usd(s.cost_usd_per_doc, 6)}/doc  p50 {secs(s.latency_ms_median)} s"
            )
        lines.append(f"   suggested: {c.suggestion.provider or DASH} ({c.suggestion.reason})")
    return "\n".join(lines)

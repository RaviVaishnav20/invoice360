"""Command line for evaluation (S-9.1). Run in the api container by `make eval`:

    python -m app.evaluation run --root /evals/private --reports /evals/reports \
        [--set amazon_in] [--stage triage|extract|all] [--provider claude|gpt]
    python -m app.evaluation draft-labels --root /evals/private --set amazon_in [--provider …]
    python -m app.evaluation compare --root /evals/private --reports /evals/reports \
        [--set amazon_in] [--stage triage|extract|all]
    python -m app.evaluation all --root /evals/private --reports /evals/reports [--provider …]
    python -m app.evaluation statements --root /evals/private --reports /evals/reports [--set hdfc]

`run` scores the samples that have an `expected.json`, prints a per-set table with cost, and
writes `<reports>/<timestamp>.md` and `.json`. `draft-labels` runs the full pipeline on the set's
samples that have no `expected.json` yet and writes `expected.draft.json` next to each.
`compare` runs the labelled samples once per provider (S-9.2) and writes
`<reports>/compare-<timestamp>.md` and `.json` with a suggested provider per stage.
`all` (S-33.1, `make eval-all`) runs every set through every stage and writes one summary,
`<reports>/all-<timestamp>.md` and `.json`, by stage, by type version and by set (`summary`).
`statements` (S-34.24, `make eval-statements`) reads each sample in `<root>/statements/` from
its page images, then text first, and writes `<reports>/statements-<timestamp>.md` comparing
the two (`app.evaluation.statements`).

Both use a temporary database that is dropped afterwards, and make real AI calls (they cost
money). Only sample names, counts and scores are printed.
"""

import argparse
import datetime as dt
import logging
import sys
import time
from collections.abc import Sequence
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

from app.evaluation import compare as comparison
from app.evaluation import report, summary
from app.evaluation import statements as statement_eval
from app.evaluation.drafts import write_draft
from app.evaluation.metrics import score_sample, summarise_sets, summarise_types
from app.evaluation.runner import (
    STAGE_CHOICES,
    STAGE_PLANS,
    StageChoice,
    all_providers,
    parse_provider,
    run_samples,
    use_provider,
)
from app.evaluation.samples import Sample, find_samples
from app.evaluation.tempdb import temporary_database

GUIDE = "See evals/README.md."


def _database(temp_db: bool) -> AbstractContextManager[object]:
    return temporary_database() if temp_db else nullcontext()


def _find(root: Path, set_name: str | None) -> list[Sample] | None:
    if not root.is_dir():
        print(f"No samples folder at {root}. {GUIDE}", file=sys.stderr)
        return None
    if set_name and not (root / set_name).is_dir():
        print(f"No set {set_name!r} in {root}. {GUIDE}", file=sys.stderr)
        return None
    samples = find_samples(root, set_name)
    if not samples:
        print(f"No samples in {root / (set_name or '')}. {GUIDE}", file=sys.stderr)
        return None
    return samples


def _labelled(root: Path, set_name: str | None) -> tuple[list[Sample], int] | None:
    """The samples with an `expected.json`, and how many were skipped without one."""
    samples = _find(root, set_name)
    if samples is None:
        return None
    labelled = [s for s in samples if s.expected_path.is_file()]
    if not labelled:
        print(
            f"None of the {len(samples)} samples has an expected.json yet. Run "
            f"`make eval-draft-labels SET=…` first, or label them by hand. {GUIDE}",
            file=sys.stderr,
        )
        return None
    return labelled, len(samples) - len(labelled)


def evaluate(
    root: Path,
    reports: Path,
    *,
    set_name: str | None = None,
    stage: StageChoice = "all",
    provider: str | None = None,
    temp_db: bool = True,
    combined: bool = False,
) -> int:
    """Score the labelled samples; returns the exit code. `combined` writes the single summary
    report (`make eval-all`) instead of the per-run one."""
    found = _labelled(root, set_name)
    if found is None:
        return 1
    labelled, unlabelled = found
    chosen = parse_provider(provider)
    use_provider(chosen)
    now = dt.datetime.now(dt.UTC)
    started = time.monotonic()
    print(f"Evaluating {len(labelled)} samples (stage {stage}); real AI calls cost money.")
    with _database(temp_db):
        outcomes = run_samples(labelled, STAGE_PLANS[stage], progress=True)
    expected = {s.id: s.expected() or {} for s in labelled}
    scores = [score_sample(o, expected[o.sample_id]) for o in outcomes]
    sets, total = summarise_sets(scores)
    info = report.RunInfo(
        started=now.strftime("%Y-%m-%d %H:%M:%S"),
        stage=stage,
        provider=chosen or "configured",
        models=tuple(sorted({m for o in outcomes for m in o.models})),
        prompt_versions=tuple(sorted({p for o in outcomes for p in o.prompt_versions})),
        samples=len(labelled),
        unlabelled=unlabelled,
        seconds=time.monotonic() - started,
    )
    stamp = now.strftime("%Y%m%d-%H%M%S")
    if combined:
        types = summarise_types(scores)
        path = summary.write(reports, stamp, info, sets, types, total, scores)
    else:
        path = report.write(reports, stamp, info, sets, total, scores)
    print()
    print(report.table(sets, total))
    print(f"\nReport: {path}")
    return 0


def compare(
    root: Path,
    reports: Path,
    *,
    set_name: str | None = None,
    stage: StageChoice = "all",
    temp_db: bool = True,
) -> int:
    """Run the labelled samples once per provider and compare them; returns the exit code."""
    found = _labelled(root, set_name)
    if found is None:
        return 1
    labelled, unlabelled = found
    providers = all_providers()
    now = dt.datetime.now(dt.UTC)
    print(
        f"Comparing {', '.join(providers)} on {len(labelled)} samples (stage {stage}); real AI "
        f"calls cost money, {len(providers)} times over."
    )
    expected = {s.id: s.expected() or {} for s in labelled}
    runs: list[comparison.ProviderRun] = []
    with _database(temp_db):
        for provider in providers:
            print(f"\n{provider}:")
            use_provider(provider)
            started = time.monotonic()
            # A new eval user per provider, so the same files aren't duplicates of each other.
            outcomes = run_samples(labelled, STAGE_PLANS[stage], progress=True)
            scores = [score_sample(o, expected[o.sample_id]) for o in outcomes]
            runs.append(
                comparison.ProviderRun(provider, outcomes, scores, time.monotonic() - started)
            )
    comparisons = comparison.compare(runs, STAGE_PLANS[stage])
    info = comparison.CompareInfo(
        started=now.strftime("%Y-%m-%d %H:%M:%S"),
        stage=stage,
        samples=len(labelled),
        unlabelled=unlabelled,
        prompt_versions=tuple(
            sorted({p for r in runs for o in r.outcomes for p in o.prompt_versions})
        ),
    )
    path = comparison.write(reports, now.strftime("%Y%m%d-%H%M%S"), info, runs, comparisons)
    print()
    print(comparison.table(comparisons))
    print(f"\nReport: {path}")
    return 0


def draft_labels(
    root: Path, set_name: str, *, provider: str | None = None, temp_db: bool = True
) -> int:
    """Write `expected.draft.json` for the set's unlabelled samples; returns the exit code."""
    samples = _find(root, set_name)
    if samples is None:
        return 1
    todo = [s for s in samples if not s.expected_path.is_file()]
    if not todo:
        print(f"Every sample in {set_name} already has an expected.json: nothing to draft.")
        return 0
    use_provider(parse_provider(provider))
    print(f"Drafting labels for {len(todo)} samples; real AI calls cost money.")
    with _database(temp_db):
        outcomes = run_samples(todo, STAGE_PLANS["all"], progress=True)
    for sample, outcome in zip(todo, outcomes, strict=True):
        write_draft(sample, outcome)
    failed = sum(1 for o in outcomes if o.error)
    print(
        f"\nWrote {len(todo)} expected.draft.json files ({failed} failed runs). Check every value "
        "against the document, then rename each to expected.json."
    )
    return 0


def statements(
    root: Path, reports: Path, *, set_name: str | None = None, temp_db: bool = True
) -> int:
    """Read the statement samples from their images, then text first; returns the exit code."""
    samples = statement_eval.find(root, set_name)
    if not samples:
        where = root / statement_eval.SET_FOLDER / (set_name or "")
        print(
            f"No statement samples in {where}: put each PDF in a folder of its own, "
            f"<bank>/<yyyy-mm>-<nn>/. {GUIDE}",
            file=sys.stderr,
        )
        return 1
    now = dt.datetime.now(dt.UTC)
    started = time.monotonic()
    print(
        f"Reading {len(samples)} statements two ways (images, then text first); real AI calls "
        "cost money, about twice over."
    )
    results: list[statement_eval.WayResult] = []
    with _database(temp_db):
        for way in statement_eval.WAYS:
            print(f"\n{way}:")
            results += statement_eval.run_way(samples, way)
    text = statement_eval.markdown(
        now.strftime("%Y-%m-%d %H:%M:%S"), results, time.monotonic() - started
    )
    path = statement_eval.write(reports, now.strftime("%Y%m%d-%H%M%S"), text)
    print()
    print(text)
    print(f"Report: {path}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.evaluation", description="Evaluation")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="score the labelled samples")
    run.add_argument("--root", type=Path, required=True)
    run.add_argument("--reports", type=Path, required=True)
    run.add_argument("--set", dest="set_name")
    run.add_argument("--stage", choices=STAGE_CHOICES, default="all")
    run.add_argument("--provider")
    both = commands.add_parser("compare", help="run every provider on the same samples")
    both.add_argument("--root", type=Path, required=True)
    both.add_argument("--reports", type=Path, required=True)
    both.add_argument("--set", dest="set_name")
    both.add_argument("--stage", choices=STAGE_CHOICES, default="all")
    every = commands.add_parser("all", help="every set and stage, one summary report")
    every.add_argument("--root", type=Path, required=True)
    every.add_argument("--reports", type=Path, required=True)
    every.add_argument("--provider")
    drafts = commands.add_parser("draft-labels", help="draft expected.json from a run")
    drafts.add_argument("--root", type=Path, required=True)
    drafts.add_argument("--set", dest="set_name", required=True)
    drafts.add_argument("--provider")
    reading = commands.add_parser("statements", help="statements from images against text first")
    reading.add_argument("--root", type=Path, required=True)
    reading.add_argument("--reports", type=Path, required=True)
    reading.add_argument("--set", dest="set_name")
    args = parser.parse_args(argv)

    # Stage logs name documents by ID only; keep the console to progress and the table.
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    try:
        if args.command == "run":
            return evaluate(
                args.root,
                args.reports,
                set_name=args.set_name or None,
                stage=args.stage,
                provider=args.provider,
            )
        if args.command == "all":
            return evaluate(args.root, args.reports, provider=args.provider, combined=True)
        if args.command == "statements":
            return statements(args.root, args.reports, set_name=args.set_name or None)
        if args.command == "compare":
            return compare(
                args.root, args.reports, set_name=args.set_name or None, stage=args.stage
            )
        return draft_labels(args.root, args.set_name, provider=args.provider)
    except ValueError as exc:  # a bad --provider
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

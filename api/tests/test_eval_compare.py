"""Provider comparison (S-9.2), with recorded AI answers (conftest's fakes): never a real AI
call."""

import json
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.evaluation import __main__ as cli
from app.evaluation import compare
from app.evaluation.compare import ProviderRun, StageSide, suggest
from app.evaluation.metrics import Outcome, StageUsage, score_sample
from app.evaluation.runner import STAGE_PLANS, _collect, create_eval_user, run_samples
from app.evaluation.samples import find_samples
from app.models import LLMCall
from tests.test_eval_runner import DOCUMENT_VALUES, add_sample, label_for

PINNED = (
    "LLM_TRIAGE_PROVIDER",
    "LLM_EXTRACT_PROVIDER",
    "LLM_TRIAGE_FALLBACK_PROVIDER",
    "LLM_EXTRACT_FALLBACK_PROVIDER",
)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "private"


@pytest.fixture
def restore_routing(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """`use_provider` writes the routing into the environment: put it back afterwards, and
    record which providers were pinned, in order."""
    for name in PINNED:
        monkeypatch.setenv(name, "claude")
    pinned: list[str] = []
    from app.evaluation.runner import use_provider as real

    def spy(provider: str | None) -> None:
        pinned.append(str(provider))
        real(provider)  # type: ignore[arg-type]

    monkeypatch.setattr(cli, "use_provider", spy)
    yield pinned
    monkeypatch.undo()
    get_settings.cache_clear()


def side(
    provider: str,
    accuracy: float | None,
    *,
    cost: str | None = "0.010000",
    latency: float | None = 2000,
    unpriced: int = 0,
    documents: int = 10,
) -> StageSide:
    return StageSide(
        provider=provider,
        models=(f"{provider}-model",),
        documents=documents,
        errors=0,
        accuracy=accuracy,
        details={},
        calls=documents,
        unpriced_calls=unpriced,
        cost_usd=Decimal(cost or 0) * documents,
        cost_usd_per_doc=Decimal(cost) if cost else None,
        latency_ms_median=latency,
        latency_ms_p90=latency,
    )


# --- the suggestion rule ---------------------------------------------------------------------


def test_clearly_more_accurate_wins_even_if_dearer() -> None:
    s = suggest([side("claude", 0.95, cost="0.020000"), side("gpt", 0.90, cost="0.001000")])
    assert (s.provider, s.fallback) == ("claude", "gpt")
    assert "more accurate" in s.reason


def test_within_the_margin_the_cheaper_wins() -> None:
    s = suggest([side("claude", 0.95, cost="0.020000"), side("gpt", 0.94, cost="0.001000")])
    assert (s.provider, s.fallback) == ("gpt", "claude")
    assert "cheaper" in s.reason


def test_unpriced_calls_fall_back_to_speed() -> None:
    s = suggest(
        [
            side("claude", 0.95, cost="0.001000", latency=4000),
            side("gpt", 0.95, cost="0.000000", latency=1500, unpriced=3),
        ]
    )
    assert s.provider == "gpt"
    assert "faster" in s.reason and "unpriced" in s.reason


def test_no_scored_sample_keeps_the_current_setting() -> None:
    s = suggest([side("claude", None, documents=0), side("gpt", None, documents=0)])
    assert s.provider is None and s.fallback is None
    assert "keep the current setting" in s.reason


def test_only_one_side_scored() -> None:
    s = suggest([side("claude", None, documents=0), side("gpt", 0.5)])
    assert (s.provider, s.fallback) == ("gpt", "claude")


# --- per-stage cost and latency --------------------------------------------------------------


def test_usage_is_split_by_stage(db: Session, root: Path) -> None:
    add_sample(root, "shop", "2025-11-01", label_for())
    user_id = create_eval_user(db)
    outcome = run_samples(find_samples(root), STAGE_PLANS["all"], user_id=user_id)[0]
    with user_session(user_id) as scoped:
        document_id = scoped.execute(text("SELECT id FROM documents")).scalar_one()
        # The fakes write no llm_calls rows: add those real calls would have (extract repaired).
        for stage, cost, ms in (
            ("triage", "0.001000", 800),
            ("extract", "0.010000", 5000),
            ("extract", None, 3000),
        ):
            scoped.add(
                LLMCall(
                    user_id=user_id,
                    document_id=document_id,
                    stage=stage,
                    provider="gpt",
                    model=f"gpt-{stage}",
                    schema_name=stage,
                    prompt_version=f"{stage}/v1",
                    status="ok",
                    latency_ms=ms,
                    cost_usd=Decimal(cost) if cost else None,
                )
            )
        scoped.commit()
    _collect(outcome, user_id, document_id)
    assert outcome.stage_usage == {
        "triage": StageUsage(1, 1, Decimal("0.001000"), 800),
        "extract": StageUsage(2, 1, Decimal("0.010000"), 8000),
    }
    run = ProviderRun("gpt", [outcome], [score_sample(outcome, label_for())], 1.0)
    extract = compare.stage_side("extract", run)
    assert extract.models == ("gpt gpt-extract",)
    assert (extract.documents, extract.calls, extract.unpriced_calls) == (1, 2, 1)
    assert extract.cost_usd_per_doc == Decimal("0.010000")
    assert extract.latency_ms_median == 8000
    assert extract.accuracy == 1.0 and extract.details == {"Lines F1": 1.0}
    triage = compare.stage_side("triage", run)
    assert triage.accuracy == 1.0 and triage.latency_ms_median == 800


# --- the command -----------------------------------------------------------------------------


def test_compare_runs_both_providers_and_reports_both_stages(
    db: Session, root: Path, tmp_path: Path, restore_routing: list[str]
) -> None:
    add_sample(root, "shop", "2025-11-01", label_for())
    wrong = label_for()
    wrong["extraction"]["grand_total"] = "999.00"
    add_sample(root, "shop", "2025-11-02", wrong)
    add_sample(root, "shop", "2025-11-03", None)  # unlabelled: skipped
    reports = tmp_path / "reports"

    assert cli.compare(root, reports, temp_db=False) == 0

    assert restore_routing == ["claude", "gpt"]
    md = next(reports.glob("compare-*.md")).read_text()
    js = next(reports.glob("compare-*.json")).read_text()
    for value in DOCUMENT_VALUES:
        assert value not in md and value not in js
    assert "## Triage" in md and "## Extract" in md
    assert "skipped without `expected.json`: 1" in md
    data = json.loads(js)
    assert [s["stage"] for s in data["stages"]] == ["triage", "extract"]
    for stage in data["stages"]:
        assert [s["provider"] for s in stage["sides"]] == ["claude", "gpt"]
        assert stage["suggestion"]["provider"] in ("claude", "gpt")
    extract = data["stages"][1]
    claude, gpt = (s["accuracy"] for s in extract["sides"])
    assert claude == gpt and 0.5 < claude < 1.0  # the same recorded answers, one total wrong
    # The fakes log no calls: no cost or speed to tell them apart, so the first is kept.
    assert "no cost or speed difference" in extract["suggestion"]["reason"]
    assert "LLM_EXTRACT_PROVIDER=claude" in data["env"]
    assert "LLM_EXTRACT_FALLBACK_PROVIDER=" in md


def test_compare_triage_only_has_no_extraction(
    db: Session, root: Path, tmp_path: Path, restore_routing: list[str]
) -> None:
    add_sample(root, "shop", "2025-11-01", label_for())
    assert cli.compare(root, tmp_path / "r", stage="triage", temp_db=False) == 0
    data = json.loads(next((tmp_path / "r").glob("compare-*.json")).read_text())
    assert [s["stage"] for s in data["stages"]] == ["triage"]


def test_compare_needs_labelled_samples(
    db: Session, root: Path, tmp_path: Path, restore_routing: list[str]
) -> None:
    add_sample(root, "shop", "2025-11-01", None)
    assert cli.compare(root, tmp_path / "r", temp_db=False) == 1
    assert restore_routing == []


def test_main_parses_compare(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: dict[str, object] = {}

    def fake(root: Path, reports: Path, **kwargs: object) -> int:
        seen.update(kwargs, root=root)
        return 0

    monkeypatch.setattr(cli, "compare", fake)
    argv = ["compare", "--root", str(tmp_path), "--reports", str(tmp_path), "--stage", "triage"]
    assert cli.main(argv) == 0
    assert seen == {"root": tmp_path, "set_name": None, "stage": "triage"}


def test_outcome_without_calls_has_no_stage_usage() -> None:
    run = ProviderRun("claude", [Outcome("a/1", "a", STAGE_PLANS["all"])], [], 0.0)
    triage = compare.stage_side("triage", run)
    assert triage.documents == 0 and triage.cost_usd_per_doc is None
    assert triage.latency_ms_median is None

"""Eval runner, reports and draft labels (S-9.1), against the test database with recorded AI
answers (conftest's fakes): never a real AI call."""

import itertools
import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.evaluation import __main__ as cli
from app.evaluation import report, tempdb
from app.evaluation.drafts import DRAFT_NOTE
from app.evaluation.metrics import score_sample, summarise_sets
from app.evaluation.runner import (
    STAGE_PLANS,
    create_eval_user,
    parse_provider,
    run_samples,
    use_provider,
)
from app.evaluation.samples import DRAFT, EXPECTED, find_samples
from app.llm.base import LLMProviderError
from app.models import LLMCall
from app.registry.seed import seed_types
from tests.pipeline_helpers import (
    extract_fixture,
    fake_extract,
    fake_triage,
    receipt,
    triage_fixture,
)

# Values from the recorded answers: none may appear in a report.
DOCUMENT_VALUES = ("Amazon.ae", "AE-INV-2025-000123", "404-1234567", "190.48", "Wireless mouse")


def label_for(fixture: str = "amazon_ae") -> dict[str, Any]:
    """A label that the recorded answers match exactly."""
    extraction = extract_fixture(fixture)
    return {
        "sample": {"set": "shop", "file": "receipt.jpg", "pages": 1},
        "expected_status": "processed",
        "triage": {
            "is_bill": True,
            "doc_kind": "tax_invoice",
            "merchant": "Amazon.ae",
            "country": "AE",
            "currency": "AED",
            "category": "ecommerce",
            "receipt_count": 1,
        },
        "extraction": {**extraction, "extras": {}},
    }


_sizes = itertools.count()


def unique_receipt() -> bytes:
    """A receipt photo that differs from every other one in the test (no duplicates)."""
    return receipt(size=(900 + next(_sizes), 1200))


def add_sample(
    root: Path, set_: str, name: str, label: dict[str, Any] | None, pages: int = 1
) -> Path:
    folder = root / set_ / name
    folder.mkdir(parents=True)
    for page in range(1, pages + 1):
        (folder / f"page-{page}.jpg").write_bytes(unique_receipt())
    if label is not None:
        (folder / EXPECTED).write_text(json.dumps(label))
    return folder


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "private"


def test_find_samples_skips_labels_notes_and_hidden(root: Path) -> None:
    add_sample(root, "shop", "2025-11-01", label_for())
    folder = add_sample(root, "shop", "2025-11-02", None, pages=2)
    (folder / "notes.md").write_text("x")
    (root / "shop" / ".hidden").mkdir()
    (root / "shop" / ".hidden" / "a.jpg").write_bytes(b"x")
    (root / "shop" / "empty").mkdir()
    samples = find_samples(root)
    assert [s.id for s in samples] == ["shop/2025-11-01", "shop/2025-11-02"]
    assert [p.name for p in samples[1].files] == ["page-1.jpg", "page-2.jpg"]
    assert samples[1].expected() is None


def test_a_full_run_scores_a_correct_sample(db: Session, root: Path) -> None:
    add_sample(root, "shop", "2025-11-01", label_for())
    samples = find_samples(root)
    outcomes = run_samples(samples, STAGE_PLANS["all"])
    assert outcomes[0].error is None
    assert outcomes[0].status == "processed"
    score = score_sample(outcomes[0], samples[0].expected() or {})
    assert score.status_ok and score.triage_ok
    assert score.wrong_fields == []
    assert score.lines is not None and score.lines.f1 == 1.0


def test_several_photos_become_one_document(db: Session, root: Path) -> None:
    add_sample(root, "shop", "2025-11-01", label_for(), pages=2)
    outcomes = run_samples(find_samples(root), STAGE_PLANS["all"])
    assert outcomes[0].status == "processed"


def test_a_non_bill_stops_after_triage(
    db: Session, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_triage(monkeypatch, "selfie")
    extract = fake_extract(monkeypatch)
    add_sample(root, "non_bills", "2025-11-01", None)
    outcomes = run_samples(find_samples(root), STAGE_PLANS["all"])
    assert outcomes[0].status == "not_a_bill"
    assert extract.requests == []


def test_stage_triage_skips_extraction(
    db: Session, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    extract = fake_extract(monkeypatch)
    add_sample(root, "shop", "2025-11-01", label_for())
    samples = find_samples(root)
    outcomes = run_samples(samples, STAGE_PLANS["triage"])
    assert outcomes[0].status == "triage"
    assert outcomes[0].extraction is None
    assert extract.requests == []
    score = score_sample(outcomes[0], samples[0].expected() or {})
    assert score.triage_ok and score.fields == {} and score.status_ok is None


def test_a_failing_stage_is_recorded_and_the_run_goes_on(
    db: Session, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_extract(
        monkeypatch,
        [LLMProviderError("HTTP 503", status_code=503), extract_fixture("amazon_ae")],
    )
    add_sample(root, "shop", "2025-11-01", label_for())
    add_sample(root, "shop", "2025-11-02", label_for())
    first, second = run_samples(find_samples(root), STAGE_PLANS["all"])
    assert first.status == "failed" and first.error == "LLMProviderError"
    assert second.status == "processed" and second.error is None


def test_a_duplicate_sample_is_an_error_not_a_crash(db: Session, root: Path) -> None:
    folder = add_sample(root, "shop", "2025-11-01", label_for())
    copy = root / "shop" / "2025-11-02"
    copy.mkdir()
    (copy / "page-1.jpg").write_bytes((folder / "page-1.jpg").read_bytes())
    first, second = run_samples(find_samples(root), STAGE_PLANS["all"])
    assert first.status == "processed"
    assert second.error == "DuplicateSample"


def test_cost_comes_from_the_documents_llm_calls(db: Session, root: Path) -> None:
    add_sample(root, "shop", "2025-11-01", label_for())
    samples = find_samples(root)
    user_id = create_eval_user(db)
    # The fakes write no llm_calls rows: add the ones real calls would have written.
    real_run = run_samples(samples, STAGE_PLANS["all"], user_id=user_id)
    with user_session(user_id) as scoped:
        document_id = scoped.execute(text("SELECT id FROM documents")).scalar_one()
        for stage, cost in (("triage", "0.001000"), ("extract", None)):
            scoped.add(
                LLMCall(
                    user_id=user_id,
                    document_id=document_id,
                    stage=stage,
                    provider="claude",
                    model=f"claude-{stage}",
                    schema_name=stage,
                    prompt_version=f"{stage}/v1",
                    status="ok",
                    latency_ms=1500,
                    input_tokens=100,
                    output_tokens=10,
                    cost_usd=Decimal(cost) if cost else None,
                    cost_aed=Decimal(cost) * Decimal("3.6725") if cost else None,
                )
            )
        scoped.commit()
    from app.evaluation.runner import _collect

    outcome = real_run[0]
    _collect(outcome, user_id, document_id)
    assert outcome.calls == 2 and outcome.priced_calls == 1
    assert outcome.cost_usd == Decimal("0.001000")
    assert outcome.latency_ms == 3000
    assert outcome.models == {"triage: claude claude-triage", "extract: claude claude-extract"}


def test_report_holds_scores_only(db: Session, root: Path, tmp_path: Path) -> None:
    add_sample(root, "shop", "2025-11-01", label_for())
    wrong = label_for()
    wrong["extraction"]["grand_total"] = "999.00"
    add_sample(root, "shop", "2025-11-02", wrong)
    add_sample(root, "shop", "2025-11-03", None)  # unlabelled: skipped
    reports = tmp_path / "reports"

    assert cli.evaluate(root, reports, temp_db=False) == 0

    md = next(reports.glob("*.md")).read_text()
    js = next(reports.glob("*.json")).read_text()
    for value in DOCUMENT_VALUES:
        assert value not in md and value not in js
    assert "shop/2025-11-02" in md and "`grand_total`" in md
    assert "skipped without `expected.json`: 1" in md
    data = json.loads(js)
    assert data["all"]["samples"] == 2
    assert data["all"]["errors"] == 0
    assert data["all"]["status_acc"] == 1.0  # both validate; only the total is off
    assert data["all"]["field_acc_by_name"]["grand_total"] == 0.5


def test_eval_all_writes_one_summary_by_stage_type_and_set(
    db: Session, root: Path, tmp_path: Path
) -> None:
    add_sample(root, "shop", "2025-11-01", label_for())
    wrong = label_for()
    wrong["extraction"]["grand_total"] = "999.00"
    add_sample(root, "shop", "2025-11-02", wrong)
    add_sample(root, "uae", "2025-11-03", label_for())
    reports = tmp_path / "reports"
    seed_types(db, get_settings().schemas_path)
    db.commit()

    assert cli.evaluate(root, reports, temp_db=False, combined=True) == 0

    [md_path] = reports.glob("all-*.md")
    [js_path] = reports.glob("all-*.json")
    md, js = md_path.read_text(), js_path.read_text()
    for value in DOCUMENT_VALUES:
        assert value not in md and value not in js
    for heading in ("## By stage", "## By type", "## By set", "## Samples"):
        assert heading in md
    data = json.loads(js)
    assert [r["stage"] for r in data["stages"]] == ["triage", "extract", "validate"]
    triage, extract, validate = data["stages"]
    assert (triage["samples"], extract["samples"], validate["samples"]) == (3, 3, 3)
    assert [s["name"] for s in data["sets"]] == ["shop", "uae"]
    # Every sample was extracted with the same type version, named in the report.
    [typed] = data["types"]
    assert typed["samples"] == 3 and typed["name"].startswith("amazon.ae.tax_invoice v")
    assert typed["field_acc_by_name"]["grand_total"] == 2 / 3
    assert all(s["type"] == typed["name"] for s in data["samples"])
    assert f"| {typed['name']} |" in md


def test_eval_all_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[dict[str, Any]] = []

    def evaluate(*args: object, **kwargs: Any) -> int:
        calls.append(kwargs)
        return 0

    monkeypatch.setattr(cli, "evaluate", evaluate)
    assert cli.main(["all", "--root", str(tmp_path), "--reports", str(tmp_path)]) == 0
    assert calls == [{"provider": None, "combined": True}]


def test_table_has_a_row_per_set_and_the_total(db: Session) -> None:
    label = label_for()
    from app.evaluation.metrics import Outcome

    scores = [
        score_sample(
            Outcome(
                "a/1",
                "a",
                STAGE_PLANS["all"],
                status="processed",
                triage=triage_fixture("amazon_invoice"),
                extraction=label["extraction"],
            ),
            label,
        ),
        score_sample(Outcome("b/1", "b", STAGE_PLANS["all"], status="failed", error="X"), label),
    ]
    sets, total = summarise_sets(scores)
    lines = report.table(sets, total).splitlines()
    assert lines[0].startswith("Set")
    assert [line.split()[0] for line in lines[2:4]] == ["a", "b"]
    assert lines[5].split()[0] == "all"
    assert "Total cost: USD" in lines[-1]


def test_no_labelled_samples_is_an_error(db: Session, root: Path, tmp_path: Path) -> None:
    add_sample(root, "shop", "2025-11-01", None)
    assert cli.evaluate(root, tmp_path / "r", temp_db=False) == 1
    assert cli.evaluate(tmp_path / "missing", tmp_path / "r", temp_db=False) == 1


def test_draft_labels_are_written_and_expected_is_left_alone(
    db: Session, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    labelled = add_sample(root, "shop", "2025-11-01", label_for())
    before = (labelled / EXPECTED).read_text()
    todo = add_sample(root, "shop", "2025-11-02", None)
    extract = fake_extract(monkeypatch)

    assert cli.draft_labels(root, "shop", temp_db=False) == 0

    assert len(extract.requests) == 1  # only the unlabelled sample ran
    assert (labelled / EXPECTED).read_text() == before
    assert not (labelled / DRAFT).exists()
    draft = json.loads((todo / DRAFT).read_text())
    assert draft["sample"]["notes"] == DRAFT_NOTE
    assert draft["expected_status"] == "processed"
    assert draft["triage"]["merchant"] == "Amazon.ae"
    assert draft["triage"]["receipt_count"] == 1
    assert draft["triage"]["source_kind"] == "pdf"
    assert draft["extraction"]["grand_total"] == "200.00"
    assert len(draft["extraction"]["line_items"]) == 2
    assert draft["extraction"]["line_items"][0]["extras"] == {}
    # A draft of the right shape scores full marks once renamed.
    (todo / DRAFT).rename(todo / EXPECTED)
    outcomes = run_samples(find_samples(root, "shop")[1:], STAGE_PLANS["all"])
    score = score_sample(outcomes[0], json.loads((todo / EXPECTED).read_text()))
    assert score.wrong_fields == [] and score.wrong_triage == []


def test_draft_for_a_non_bill(db: Session, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_triage(monkeypatch, "selfie")
    folder = add_sample(root, "non_bills", "2025-11-01", None)
    assert cli.draft_labels(root, "non_bills", temp_db=False) == 0
    draft = json.loads((folder / DRAFT).read_text())
    assert draft["expected_status"] == "not_a_bill"
    assert draft["triage"] == {
        "is_bill": False,
        "doc_kind": "not_a_bill",
        "reason": None,
        "source_kind": "photo",
    }
    assert "extraction" not in draft


def test_provider_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    assert parse_provider(None) is None
    assert parse_provider("all") is None
    assert parse_provider("openai") == "gpt"
    with pytest.raises(ValueError, match="unknown provider"):
        parse_provider("gemini")
    for name in (
        "LLM_TRIAGE_PROVIDER",
        "LLM_EXTRACT_PROVIDER",
        "LLM_TRIAGE_FALLBACK_PROVIDER",
        "LLM_EXTRACT_FALLBACK_PROVIDER",
    ):
        monkeypatch.setenv(name, "claude")
    use_provider("gpt")
    from app.config import Stage, get_settings

    settings = get_settings()
    assert settings.stage_model(Stage.TRIAGE)[0] == "gpt"
    assert settings.stage_model(Stage.EXTRACT)[0] == "gpt"
    assert settings.stage_fallback(Stage.EXTRACT) is None
    monkeypatch.undo()
    get_settings.cache_clear()


def test_temporary_database_is_migrated_and_dropped(owner_engine: Engine) -> None:
    name = tempdb.database_name()
    with tempdb.temporary_database(name):
        from app.db import get_sessionmaker

        with get_sessionmaker()() as session:
            assert session.execute(text("SELECT current_database()")).scalar() == name
            # The seeded invoice types are there, so samples use them (S-33.1).
            keys = set(session.scalars(text("SELECT key FROM invoice_types")))
            assert "amazon.ae.tax_invoice" in keys
            user_id = create_eval_user(session)
            assert isinstance(user_id, uuid.UUID)
    with owner_engine.connect() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}
        ).first()
        back = conn.execute(text("SELECT current_database()")).scalar()
    assert exists is None
    assert back == "invoice360_test"
    from app.config import get_settings

    assert get_settings().secret("database_url").get_secret_value().endswith("/invoice360_test")


@pytest.mark.parametrize("name", ["invoice360", "invoice360_test", 'invoice360_eval_x"; --'])
def test_temp_database_refuses_other_names(name: str) -> None:
    with pytest.raises(ValueError, match="not an eval database"):
        tempdb.drop_database(name)

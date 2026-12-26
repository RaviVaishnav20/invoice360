"""`make eval-statements` (S-34.24): statement samples read from their images, then text first,
against the test database with recorded page answers: never a real AI call."""

import datetime as dt
import json
from collections import Counter
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session

from app.config import get_settings
from app.evaluation import __main__ as cli
from app.evaluation import statements as statement_eval
from app.evaluation.samples import EXPECTED
from app.evaluation.statements import RowKey, WayResult, expected_rows, rows_right, verdict
from app.registry.seed import seed_types
from tests.pipeline_helpers import fake_statement_pages
from tests.test_preprocess_pdf import digital_pdf, encrypted_pdf
from tests.test_statement_text_first import GOOD

D = Decimal
DAY = dt.date(2026, 11, 3)


def key(amount: str, direction: str = "debit", balance: str | None = None) -> RowKey:
    return RowKey(DAY, D(amount), direction, None if balance is None else D(balance))


def label(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"expected_status": "processed", "extraction": {"transactions": rows}}


# --- Scoring ---


def test_expected_rows_skip_the_templates_blank_row() -> None:
    rows = expected_rows(
        label(
            [
                {"date": "2026-11-03", "debit": "1,120.50", "credit": None, "balance": "10.00"},
                {"date": "2026-11-04", "debit": None, "credit": "5.00"},
                {"date": None, "debit": None, "credit": None, "balance": None},
            ]
        )
    )
    assert rows == [
        RowKey(DAY, D("1120.50"), "debit", D("10.00")),
        RowKey(dt.date(2026, 11, 4), D("5.00"), "credit", None),
    ]


def test_a_row_is_right_with_its_date_amount_direction_and_labelled_balance() -> None:
    expected = [key("10.00", balance="90.00"), key("10.00"), key("5.00", "credit")]
    assert rows_right([key("10.00", balance="90.00"), key("5.00", "credit")], expected) == 2
    assert rows_right([key("10.00", balance="91.00")], expected[:1]) == 0  # wrong balance
    assert rows_right([key("5.00", "debit")], expected[2:]) == 0  # wrong way round
    # Each read row counts once.
    assert rows_right([key("10.00")], [key("10.00"), key("10.00")]) == 1


def result(way: str, **values: Any) -> WayResult:
    r = WayResult("statements/bank/2026-11-01", way, status="processed")
    for name, value in values.items():
        setattr(r, name, value)
    return r


def test_verdict_text_first_as_accurate() -> None:
    image = result("image", rows_found=5, rows_expected=5, rows_right=5, checks=Counter(ok=1))
    text = result("text", rows_found=5, rows_expected=5, rows_right=5, checks=Counter(ok=1))
    assert verdict([image, text]).as_accurate is True


def test_verdict_text_first_worse() -> None:
    image = result("image", rows_found=5, rows_expected=5, rows_right=5, checks=Counter(ok=1))
    text = result("text", rows_found=6, rows_expected=5, rows_right=4, checks=Counter(failed=1))
    found = verdict([image, text])
    assert found.as_accurate is False
    assert [r.split(": ")[1] for r in found.reasons] == [
        "fewer rows right",
        "more extra rows",
        "balance checks failed",
    ]


def test_verdict_with_only_locked_samples_compares_nothing() -> None:
    assert verdict([result("image", status="locked"), result("text", status="locked")]) == (
        statement_eval.Verdict(0, None, ())
    )


# --- A run ---


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "private"


@pytest.fixture
def seeded(db: Session) -> Session:
    seed_types(db, get_settings().schemas_path)
    db.commit()
    return db


@pytest.fixture
def setting_restored(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The run sets STATEMENT_TEXT_FIRST in the environment; put it back afterwards."""
    monkeypatch.setenv("STATEMENT_TEXT_FIRST", "false")
    yield
    get_settings.cache_clear()


def add_sample(root: Path, name: str, data: bytes, rows: list[dict[str, Any]] | None) -> None:
    folder = root / "statements" / "enbd" / name
    folder.mkdir(parents=True)
    (folder / "statement.pdf").write_bytes(data)
    if rows is not None:
        (folder / EXPECTED).write_text(json.dumps(label(rows)))


def test_a_sample_is_read_both_ways_and_the_report_holds_numbers_only(
    monkeypatch: pytest.MonkeyPatch,
    seeded: Session,
    root: Path,
    tmp_path: Path,
    setting_restored: None,
) -> None:
    router = fake_statement_pages(monkeypatch, [GOOD])
    pdf = digital_pdf([["Emirates NBD card statement page 1 of 1", "TEXT-OF-PAGE-1-END"]])
    add_sample(root, "2026-11-01", pdf, [{"date": "2026-11-03", "debit": "120.50"}])
    add_sample(root, "2026-11-02", encrypted_pdf(), None)
    reports = tmp_path / "reports"

    assert cli.statements(root, reports, temp_db=False) == 0

    # The image way sends the image; the text way sends the page's text only.
    assert [len(r["images"]) for r in router.requests] == [1, 0]
    md = next(reports.glob("statements-*.md")).read_text()
    assert "Text-first is at least as accurate on all 1 samples" in md
    assert "| statements/enbd/2026-11-01 | image | processed | 1 | 0 / 0 | 1 | 1/1 | 0 |" in md
    assert "| statements/enbd/2026-11-01 | text | processed | 1 | 1 / 0 | 1 | 1/1 | 0 |" in md
    assert "## Locked" in md and "- statements/enbd/2026-11-02" in md
    for value in ("CARREFOUR", "120.50", "1120.50", "Emirates NBD"):
        assert value not in md


def test_no_statement_samples_is_an_error(root: Path, tmp_path: Path) -> None:
    (root / "statements" / "hdfc").mkdir(parents=True)
    (root / "statements" / "hdfc" / "loose.pdf").write_bytes(b"%PDF")  # not in a sample folder
    assert cli.statements(root, tmp_path / "reports", temp_db=False) == 1

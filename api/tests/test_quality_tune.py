"""`make tune-quality` (S-6.1): grades labelled eval samples and prints a confusion table."""

import json
from pathlib import Path

import pytest

from app.pipeline.quality_tune import main
from tests.pipeline_helpers import receipt


def sample(root: Path, name: str, data: bytes, status: str | None = None) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "page-1.jpg").write_bytes(data)
    if status is not None:
        (folder / "expected.json").write_text(json.dumps({"expected_status": status}))


def test_it_prints_a_confusion_table_and_the_misgraded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sample(tmp_path, "negatives/2025-11-01", receipt(blur=6))
    sample(tmp_path, "negatives/2025-11-02", receipt())  # labelled bad, but sharp
    sample(tmp_path, "uae_supermarket/2025-11-01", receipt(), "processed")
    sample(tmp_path, "non_bills/2025-11-01", receipt(), "not_a_bill")  # no quality label

    assert main([str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "3 samples" in out and "1 skipped" in out
    rows = {line.split()[0]: line.split()[2:] for line in out.splitlines()[3:5]}
    assert rows == {"bad": ["1", "0", "1"], "good": ["0", "0", "1"]}
    assert "bad graded pass: negatives/2025-11-02" in out
    assert "blurry fail" in out


def test_an_empty_folder_says_what_to_add(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([str(tmp_path)]) == 1
    assert "negatives/" in capsys.readouterr().err

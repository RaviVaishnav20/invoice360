"""`make tune-quality`: run the quality checks on the eval samples, to help set thresholds (S-6.1).

    python -m app.pipeline.quality_tune /evals/private

Each sample folder (one document: its files plus `expected.json`) is labelled:

- **bad**, when it should be rejected as unclear: it is in the `negatives` set, or its
  `expected_status` is `unclear_image`, or its triage `reason` is `blurry` or `dark`;
- **good**, when its `expected_status` is `processed` or `needs_review`;
- skipped otherwise (selfies, menus and other non-bills say nothing about photo quality).

The files are preprocessed in memory as the pipeline does, and each page is graded with the
current `QUALITY_*` settings. A sample's grade is its worst page's. The report prints a confusion
table, the reasons, metric ranges per label and the misgraded samples. It names samples by their
folder only and never prints document content. Nothing is written or sent anywhere.
"""

import argparse
import json
import statistics
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from app.config import Settings, get_settings
from app.pipeline.preprocess import (
    DIGITAL,
    SCREENSHOT,
    PageImage,
    PdfLocked,
    Rejected,
    prepare_image,
    prepare_pdf,
)
from app.pipeline.quality import RANK, Grade, PageGrade, PageToGrade, grade_pages, measure

BAD, GOOD = "bad", "good"
NEGATIVES_SET = "negatives"
GOOD_STATUSES = {"processed", "needs_review"}
BAD_TRIAGE_REASONS = {"blurry", "dark"}
METRICS = ("blur", "brightness", "contrast", "short_edge")


@dataclass
class SampleResult:
    name: str
    label: str
    grade: Grade | None  # None: preprocessing refused or couldn't open it
    pages: list[PageGrade]
    note: str = ""


def label_of(folder: Path, root: Path) -> str | None:
    expected_file = folder / "expected.json"
    expected = json.loads(expected_file.read_text()) if expected_file.is_file() else {}
    in_negatives = folder.relative_to(root).parts[0] == NEGATIVES_SET
    status = expected.get("expected_status")
    triage_reason = (expected.get("triage") or {}).get("reason")
    if in_negatives or status == "unclear_image" or triage_reason in BAD_TRIAGE_REASONS:
        return BAD
    if status in GOOD_STATUSES:
        return GOOD
    return None


def sample_folders(root: Path) -> list[Path]:
    """Folders that hold at least one document file (anything but JSON)."""
    folders = {p.parent for p in root.rglob("*") if p.is_file() and p.suffix.lower() != ".json"}
    return sorted(f for f in folders if not any(part.startswith(".") for part in f.parts))


def page_images(path: Path, settings: Settings) -> list[PageImage]:
    data = path.read_bytes()
    if data[:5] == b"%PDF-":
        return prepare_pdf(
            data,
            dpi=settings.pdf_render_dpi,
            max_pages=settings.pdf_max_pages,
            max_pixels=settings.image_max_pixels,
            text_min_chars=settings.pdf_text_min_chars,
            jpeg_quality=settings.image_jpeg_quality,
        )
    return prepare_image(
        data,
        max_long_edge=settings.image_max_long_edge,
        max_pixels=settings.image_max_pixels,
        jpeg_quality=settings.image_jpeg_quality,
        tile_ratio=settings.image_tile_ratio,
    )


def check_sample(folder: Path, root: Path, label: str, settings: Settings) -> SampleResult:
    name = str(folder.relative_to(root))
    files = sorted(
        p for p in folder.iterdir() if p.is_file() and p.suffix.lower() not in (".json", ".md")
    )
    to_grade: list[PageToGrade] = []
    try:
        for path in files:
            for image in page_images(path, settings):
                rendered = image.source_kind == SCREENSHOT or image.pdf_kind == DIGITAL
                to_grade.append(
                    PageToGrade(measure(image.data), rendered, image.pdf_kind is not None)
                )
    except PdfLocked:
        return SampleResult(name, label, None, [], "password protected")
    except Rejected as exc:
        return SampleResult(name, label, None, [], f"refused: {exc.code}")
    if not to_grade:
        return SampleResult(name, label, None, [], "no pages")
    pages = grade_pages(to_grade, settings)
    worst = max((p.grade for p in pages), key=RANK.__getitem__)
    return SampleResult(name, label, worst, pages)


def _summary(values: list[float]) -> str:
    if not values:
        return f"{'-':>22}"
    low, mid, high = min(values), statistics.median(values), max(values)
    return f"{low:>7.0f}{mid:>8.0f}{high:>7.0f}"


def report(results: list[SampleResult], skipped: int, root: Path) -> str:
    graded = [r for r in results if r.grade is not None]
    lines = [f"Quality checks on {len(graded)} samples in {root} ({skipped} skipped: no label)", ""]

    grades = (Grade.FAIL, Grade.BORDERLINE, Grade.PASS)
    lines.append(f"{'':<12}" + "".join(f"{g.value:>12}" for g in grades))
    for label in (BAD, GOOD):
        rows = [r for r in graded if r.label == label]
        counts = Counter(r.grade for r in rows)
        title = f"{label} ({len(rows)})"
        lines.append(f"{title:<12}" + "".join(f"{counts[g]:>12}" for g in grades))
    lines.append("")
    lines.append("bad should be fail; good should be pass (borderline continues, flagged).")

    reasons = Counter(
        f"{code} {level.value}"
        for r in graded
        for page in r.pages
        for code, level in page.issues.items()
    )
    if reasons:
        lines += ["", "Issues on pages: " + ", ".join(f"{k} {n}" for k, n in reasons.most_common())]

    lines += ["", "Metrics per page, photos only (min / median / max):"]
    lines.append(f"{'':<12}" + "".join(f"{m:>22}" for m in METRICS))
    for label in (BAD, GOOD):
        photos = [p for r in graded if r.label == label for p in r.pages if not p.skipped]
        cells = [_summary([float(getattr(p.metrics, m)) for p in photos]) for m in METRICS]
        lines.append(f"{label:<12}" + "".join(cells))

    misgraded = [
        r
        for r in graded
        if (r.label == BAD and r.grade != Grade.FAIL) or (r.label == GOOD and r.grade == Grade.FAIL)
    ]
    if misgraded:
        lines += ["", "Misgraded:"]
        for r in misgraded:
            lines.append(f"  {r.label} graded {r.grade.value if r.grade else '-'}: {r.name}")
            for no, page in enumerate(r.pages, start=1):
                m = page.metrics
                issues = ", ".join(f"{c} {g.value}" for c, g in page.issues.items()) or "no issues"
                lines.append(
                    f"    page {no}: {issues} (blur {m.blur:.0f}, brightness {m.brightness:.0f},"
                    f" contrast {m.contrast:.0f}, short edge {m.short_edge})"
                )
    not_graded = [r for r in results if r.grade is None]
    if not_graded:
        lines += ["", "Not graded:"] + [f"  {r.name}: {r.note}" for r in not_graded]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("root", type=Path, help="folder of eval samples, e.g. /evals/private")
    args = parser.parse_args(argv)
    root: Path = args.root
    if not root.is_dir():
        print(f"No samples folder at {root}. See evals/README.md.", file=sys.stderr)
        return 1

    settings = get_settings()
    results: list[SampleResult] = []
    skipped = 0
    for folder in sample_folders(root):
        label = label_of(folder, root)
        if label is None:
            skipped += 1
            continue
        results.append(check_sample(folder, root, label, settings))
    if not results:
        print(
            f"No labelled samples in {root}: add bad photos under negatives/ and good samples "
            "with expected.json (see evals/README.md).",
            file=sys.stderr,
        )
        return 1
    print(report(results, skipped, root))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Eval samples on disk: `<root>/<set>/<sample>/{document files, expected.json}` (evals/README.md).

A sample folder is one document: one PDF, or one or more images (`page-1.jpg`, `page-2.jpg`…,
combined into one document as a multi-photo upload is). Files whose names end in `.json` or `.md`
are labels and notes, never document pages.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EXPECTED = "expected.json"
DRAFT = "expected.draft.json"
_NOT_PAGES = (".json", ".md")


@dataclass(frozen=True)
class Sample:
    set: str
    name: str  # the sample folder's name
    folder: Path
    files: tuple[Path, ...]  # document files, sorted by name

    @property
    def id(self) -> str:
        """`<set>/<sample>`: how reports name a sample (folder names only, no content)."""
        return f"{self.set}/{self.name}"

    @property
    def expected_path(self) -> Path:
        return self.folder / EXPECTED

    def expected(self) -> dict[str, Any] | None:
        """The hand-checked label, or None if the sample has none yet."""
        if not self.expected_path.is_file():
            return None
        data: dict[str, Any] = json.loads(self.expected_path.read_text(encoding="utf-8"))
        return data


def _hidden(path: Path, root: Path) -> bool:
    return any(part.startswith(".") for part in path.relative_to(root).parts)


def find_samples(root: Path, set_name: str | None = None) -> list[Sample]:
    """Every sample folder under `root` (or under `root/<set_name>`), sorted by set and name.
    A folder counts when it holds at least one document file, directly in `<set>/<sample>/`."""
    samples: list[Sample] = []
    sets = [root / set_name] if set_name else sorted(p for p in root.iterdir() if p.is_dir())
    for set_dir in sets:
        if not set_dir.is_dir() or _hidden(set_dir, root):
            continue
        for folder in sorted(p for p in set_dir.iterdir() if p.is_dir()):
            if _hidden(folder, root):
                continue
            files = tuple(
                sorted(
                    p
                    for p in folder.iterdir()
                    if p.is_file()
                    and not p.name.startswith(".")
                    and not p.name.lower().endswith(_NOT_PAGES)
                )
            )
            if files:
                samples.append(Sample(set_dir.name, folder.name, folder, files))
    return samples

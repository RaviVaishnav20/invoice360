"""A digital PDF page as markdown, for reading a statement from its text (S-34.24, §9.3).

Two kinds of content, in the page's top-to-bottom order:

- **Ruled tables** (`find_tables(strategy="lines")`): as markdown tables, column headers kept.
  Only tables drawn with lines are taken: PyMuPDF's text strategy guesses columns from gaps and
  can join a debit and a credit column into one, which would turn money the wrong way round.
- **Everything else**, borderless tables included: text lines with their words placed at their
  horizontal position on the page (like `pdftotext -layout`), in a fenced block, so a number
  stays under its column's header and a debit can be told from a credit.

A misread still can't pass quietly: the page's balance checks run on the answer, and a page that
doesn't add up is read again from its image (`app.statements.extract`).

The result is document content: never log it.
"""

import statistics
from dataclasses import dataclass

import pymupdf

# PyMuPDF prints a tip about its optional layout package to stdout; the worker logs don't want it.
pymupdf.no_recommend_layout()

# Characters per line at most: a page is about 100 columns of 9-point text; wider is cut back.
MAX_COLUMNS = 220
# A gap of this many characters or more between two words is a gap between columns.
COLUMN_GAP = 2
# A table needs a header and at least one row, and two columns, to be read as a table.
MIN_TABLE_ROWS = 2
MIN_TABLE_COLS = 2


@dataclass(frozen=True)
class _Word:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str

    @property
    def middle(self) -> float:
        return (self.y0 + self.y1) / 2


def _tables(page: pymupdf.Page) -> list[tuple[pymupdf.Rect, str]]:
    """The page's ruled tables as (box, markdown)."""
    try:
        found = page.find_tables(strategy="lines").tables
    except (RuntimeError, ValueError):  # a damaged drawing; the page is still read as text
        return []
    out: list[tuple[pymupdf.Rect, str]] = []
    for table in found:
        if table.row_count < MIN_TABLE_ROWS or table.col_count < MIN_TABLE_COLS:
            continue
        markdown = table.to_markdown(clean=False).replace("\x00", "").strip()
        if markdown:
            out.append((pymupdf.Rect(table.bbox), markdown))
    return out


def _inside(word: _Word, boxes: list[pymupdf.Rect]) -> bool:
    x, y = (word.x0 + word.x1) / 2, word.middle
    return any(box.x0 <= x <= box.x1 and box.y0 <= y <= box.y1 for box in boxes)


def _lines(words: list[_Word]) -> list[list[_Word]]:
    """Words grouped into printed lines: a word whose middle is within half a line height of the
    line's first word is on that line."""
    if not words:
        return []
    height = statistics.median(w.y1 - w.y0 for w in words) or 1.0
    lines: list[list[_Word]] = []
    for word in sorted(words, key=lambda w: (w.middle, w.x0)):
        if lines and abs(word.middle - lines[-1][0].middle) <= height / 2:
            lines[-1].append(word)
        else:
            lines.append([word])
    return [sorted(line, key=lambda w: w.x0) for line in lines]


def _layout(line: list[_Word], char_width: float) -> str:
    """One printed line: words of one phrase (a gap under `COLUMN_GAP` characters) joined by a
    space; after a wider gap, the next word starts at its column on the page."""
    out = ""
    previous: _Word | None = None
    for word in line:
        if previous is not None and word.x0 - previous.x1 < COLUMN_GAP * char_width:
            out += " " + word.text
        else:
            column = min(int(word.x0 / char_width), MAX_COLUMNS)
            gap = column - len(out)
            out += (" " * gap if gap > 0 else (" " if out else "")) + word.text
        previous = word
    return out.rstrip()


def _text_block(lines: list[str]) -> str:
    """Lines as one fenced block, their common left margin removed."""
    margin = min(len(s) - len(s.lstrip(" ")) for s in lines if s.strip())
    body = "\n".join(s[margin:] for s in lines)
    return f"```text\n{body}\n```"


def page_markdown(page: pymupdf.Page) -> str | None:
    """The page as markdown, or None when it has no text."""
    tables = _tables(page)
    boxes = [box for box, _ in tables]
    words = [
        _Word(x0, y0, x1, y1, text.replace("\x00", ""))
        for x0, y0, x1, y1, text, *_ in page.get_text("words", sort=True)
        if text.strip()
    ]
    if not words:
        return None
    widths = [(w.x1 - w.x0) / len(w.text) for w in words if len(w.text) > 0 and w.x1 > w.x0]
    char_width = statistics.median(widths) if widths else 5.0
    # (top of the piece, is a table, its text), in page order.
    pieces: list[tuple[float, bool, str]] = [(box.y0, True, md) for box, md in tables]
    for line in _lines([w for w in words if not _inside(w, boxes)]):
        pieces.append((min(w.y0 for w in line), False, _layout(line, char_width)))
    pieces.sort(key=lambda p: p[0])

    parts: list[str] = []
    run: list[str] = []
    for _, is_table, text in pieces:
        if is_table:
            if run:
                parts.append(_text_block(run))
                run = []
            parts.append(text)
        else:
            run.append(text)
    if run:
        parts.append(_text_block(run))
    return "\n\n".join(parts) or None

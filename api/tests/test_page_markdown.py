"""A digital PDF page as markdown (S-34.24): ruled tables as markdown tables with their headers,
other text with each word at its column, so a debit stays apart from a credit."""

import pymupdf

from app.pipeline.page_markdown import page_markdown
from app.pipeline.preprocess import DIGITAL, SCANNED, prepare_pdf
from tests.test_preprocess_pdf import scanned_pdf

COLUMNS = [40, 110, 320, 390, 460, 540]
HEADER = ["Date", "Description", "Debit", "Credit", "Balance"]
ROWS = [
    ["02/11/2026", "CARREFOUR MOE DUBAI", "120.50", "", "879.50"],
    ["05/11/2026", "SALARY NOV", "", "5,000.00", "5,879.50"],
    ["09/11/2026", "DEWA BILL PAYMENT", "310.00", "", "5,569.50"],
]


def statement_pdf(*, ruled: bool) -> bytes:
    """A made-up one-page bank statement: header lines, a 5-column table, a closing line."""
    pdf = pymupdf.open()
    page = pdf.new_page(width=595, height=842)
    page.insert_text((40, 50), "Example Bank PJSC", fontsize=14)
    page.insert_text((40, 70), "Account statement 01/11/2026 to 30/11/2026", fontsize=9)
    page.insert_text((40, 85), "Opening balance 1,000.00 AED", fontsize=9)
    y = 120
    for row in [HEADER, *ROWS]:
        for x, cell in zip(COLUMNS, row, strict=False):
            page.insert_text((x + 3, y), cell, fontsize=9)
        if ruled:
            page.draw_line((COLUMNS[0], y + 4), (COLUMNS[-1], y + 4))
        y += 18
    if ruled:
        page.draw_line((COLUMNS[0], 106), (COLUMNS[-1], 106))
        for x in COLUMNS:
            page.draw_line((x, 106), (x, y - 14))
    page.insert_text((40, y + 20), "Closing balance 5,569.50 AED", fontsize=9)
    data: bytes = pdf.tobytes()
    return data


def markdown_of(data: bytes) -> str:
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        markdown = page_markdown(pdf[0])
    assert markdown is not None
    return markdown


def test_a_ruled_table_becomes_a_markdown_table_with_its_columns() -> None:
    markdown = markdown_of(statement_pdf(ruled=True))

    assert "|Date|Description|Debit|Credit|Balance|" in markdown
    assert "|02/11/2026|CARREFOUR MOE DUBAI|120.50||879.50|" in markdown
    assert "|05/11/2026|SALARY NOV||5,000.00|5,879.50|" in markdown
    assert "|09/11/2026|DEWA BILL PAYMENT|310.00||5,569.50|" in markdown
    # The text around the table, in page order: header lines first, the closing line last.
    assert markdown.index("Opening balance") < markdown.index("|Date|") < markdown.index("Closing")


def test_a_borderless_table_keeps_each_amount_under_its_column() -> None:
    markdown = markdown_of(statement_pdf(ruled=False))
    lines = markdown.splitlines()

    assert lines[0] == "```text" and lines[-1] == "```"
    header = next(line for line in lines if "Description" in line)
    salary = next(line for line in lines if "SALARY NOV" in line)
    carrefour = next(line for line in lines if "CARREFOUR MOE DUBAI" in line)  # one phrase
    # The credit sits under "Credit", the debit under "Debit".
    assert abs(salary.index("5,000.00") - header.index("Credit")) <= 2
    assert abs(carrefour.index("120.50") - header.index("Debit")) <= 2


def test_prepare_pdf_keeps_markdown_for_digital_pages_only() -> None:
    options = {
        "dpi": 72,
        "max_pages": 5,
        "max_pixels": 10_000_000,
        "text_min_chars": 20,
        "jpeg_quality": 80,
    }
    digital = prepare_pdf(statement_pdf(ruled=True), **options)  # type: ignore[arg-type]
    assert digital[0].pdf_kind == DIGITAL
    assert digital[0].markdown is not None and "|Date|" in digital[0].markdown

    scanned = prepare_pdf(scanned_pdf(1), **options)  # type: ignore[arg-type]
    assert scanned[0].pdf_kind == SCANNED
    assert scanned[0].markdown is None


def test_a_page_with_no_text_has_no_markdown() -> None:
    pdf = pymupdf.open()
    pdf.new_page()
    assert page_markdown(pdf[0]) is None

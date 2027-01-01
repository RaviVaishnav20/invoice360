"""Rendering an email to a PDF with headless Chromium (S-32.1, `app.google.render`).

These tests start the real browser (installed in the API image). They prove that nothing the
email points at is fetched and its scripts don't run, while its own `cid:` images are shown. They
run as root in the test container, where Chromium's sandbox can't start; the renderer service runs
it with the sandbox on and checks that at start (S-36.8, `app.render_service check`).
"""

import datetime as dt
import io
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import pymupdf
import pytest
from PIL import Image

from app.google import render
from app.google.render import EmailContent


class _Spy(BaseHTTPRequestHandler):
    hits: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        _Spy.hits.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "image/gif")
        self.end_headers()
        self.wfile.write(b"GIF89a")

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def spy() -> Iterator[str]:
    """A local web server that records every request: the email's "remote" content points at it."""
    _Spy.hits = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Spy)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def content(
    html: str | None, plain: str | None = None, images: dict[str, bytes] | None = None
) -> EmailContent:
    return EmailContent(
        html=html,
        plain=plain,
        from_name="Noon",
        from_email="orders@noon.com",
        subject="Your order N123",
        sent_at=dt.datetime(2026, 11, 12, 9, 30, tzinfo=dt.UTC),
        images=images or {},
    )


def pdf_text(pdf: bytes) -> str:
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        return "".join(page.get_text() for page in doc)


def green_images(pdf: bytes) -> int:
    """How many of the PDF's images are the green logo."""
    count = 0
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        for page in doc:
            for image in page.get_images():
                pix = pymupdf.Pixmap(doc, image[0])
                if pix.n >= 3 and pix.width >= 10:
                    r, g, b = pix.pixel(pix.width // 2, pix.height // 2)[:3]
                    count += int(g > 100 and r < 50 and b < 50)
    return count


def render_email(content: EmailContent) -> bytes:
    return render.render_pdf(content, sandbox=False)


def test_remote_content_is_blocked_and_scripts_dont_run(spy: str) -> None:
    html = f"""
    <html><head>
      <link rel="stylesheet" href="{spy}/style.css">
      <style>@import url("{spy}/import.css"); body {{ background: url("{spy}/bg.png"); }}</style>
      <meta http-equiv="refresh" content="0; url={spy}/refresh">
    </head><body>
      <img src="{spy}/pixel.gif" width="1" height="1">
      <iframe src="{spy}/frame"></iframe>
      <p id="t">Order total AED 199.00</p>
      <script>document.getElementById("t").textContent = "SCRIPT RAN";</script>
      <script src="{spy}/script.js"></script>
    </body></html>"""
    pdf = render_email(content(html))
    assert pdf.startswith(b"%PDF-")
    text = pdf_text(pdf)
    assert "Order total AED 199.00" in text
    assert "SCRIPT RAN" not in text
    # The header names the email.
    assert "Noon <orders@noon.com>" in text and "Your order N123" in text
    assert "12 Nov 2026" in text
    assert _Spy.hits == []


def test_the_emails_own_images_are_shown() -> None:
    logo = io.BytesIO()
    Image.new("RGB", (60, 20), "green").save(logo, "PNG")
    html = '<p>Thanks</p><img src="cid:logo@noon" width="60" height="20">'
    pdf = render_email(content(html, images={"logo@noon": logo.getvalue()}))
    assert green_images(pdf) == 1
    # An unknown cid stays a blocked request: no image of its own is shown.
    assert "data:image" not in render.build_page(content(html))
    assert green_images(render_email(content(html))) == 0


def test_a_plain_text_email_is_rendered_escaped() -> None:
    pdf = render_email(content(None, "Line one <b>not bold</b>\nTotal: AED 10"))
    text = pdf_text(pdf)
    assert "Line one <b>not bold</b>" in text and "Total: AED 10" in text


def test_a_long_email_keeps_its_first_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(render, "MAX_PAGES", 2)
    html = "".join(f"<p style='page-break-after:always'>Page {i}</p>" for i in range(5))
    with pymupdf.open(stream=render_email(content(html)), filetype="pdf") as doc:
        assert doc.page_count == 2


def test_images_that_arent_images_are_left_out() -> None:
    page = render.build_page(content('<img src="cid:x">', images={"x": b"<svg onload=alert(1)>"}))
    assert "data:image" not in page and "cid:x" in page

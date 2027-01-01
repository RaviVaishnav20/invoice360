"""Rendering an email with no attachment to a PDF (S-32.1, architecture §8.4).

The email's HTML (or its plain text) is printed to a PDF by headless Chromium (Playwright). The
PDF holds both the picture of the email and its text, so the PDF preprocessing (S-5.3) reads it
like any digital PDF.

Nothing the email points at is fetched:
- JavaScript is off, and every request the page makes is aborted (tracking pixels, remote images
  and stylesheets, fonts, iframes, redirects), with the browser context offline;
- a Content-Security-Policy is put first, allowing only inline styles and `data:` images, and
  `<meta http-equiv="refresh">` is taken out (it would navigate away from the email);
- images the email carries itself (`cid:` parts, such as a logo) are put inline as `data:` URLs,
  each one checked to be an image by its bytes and capped in size.

A short header with the sender, subject and date goes above the email, so the reader of the PDF
knows when it was sent. Nothing here logs the email's contents.

Chromium runs in the `renderer` service (S-36.8, `app.render_service`), never in a worker: a
container of its own with no secrets, no volumes and no internet, as a normal user with
Chromium's sandbox on. A worker calls `render_email`, which sends the email there over HTTP;
the renderer calls `render_pdf`.
"""

import base64
import datetime as dt
import html
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass

import httpx2
import pymupdf

from app.documents.filetypes import sniff

log = logging.getLogger(__name__)

TIMEOUT_MS = 20_000
# The worker waits this long for the renderer: Chromium's own timeout, plus starting it.
CLIENT_TIMEOUT_SECONDS = 60.0
MAX_PDF_BYTES = 50 * 1024 * 1024
# Waits before trying again when the renderer can't be reached (it may be starting).
CONNECT_RETRY_SECONDS = (2.0, 5.0, 10.0)
MAX_PAGES = 10
MAX_HTML_CHARS = 2_000_000
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_IMAGES_BYTES = 8 * 1024 * 1024

CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:"

_GIF = (b"GIF87a", b"GIF89a")
_CID = re.compile(r"""cid:([^"'\s>)]+)""", re.IGNORECASE)
# `<meta http-equiv="refresh">` would navigate away from the email (to a blocked page).
_REFRESH = re.compile(r"<meta\b[^>]*http-equiv\s*=\s*[\"']?\s*refresh[^>]*>", re.IGNORECASE)


class RenderError(Exception):
    """The email couldn't be rendered."""


@dataclass(frozen=True)
class EmailContent:
    html: str | None
    plain: str | None
    from_name: str | None
    from_email: str | None
    subject: str | None
    sent_at: dt.datetime | None
    images: Mapping[str, bytes]  # Content-ID → bytes of the images the HTML may show

    def __repr__(self) -> str:  # never shows the email
        return "EmailContent()"


def _image_mime(data: bytes) -> str | None:
    if data.startswith(_GIF):
        return "image/gif"
    found = sniff(data[:32])
    return found.mime if found is not None and found.mime.startswith("image/") else None


def _inline_images(markup: str, images: Mapping[str, bytes]) -> str:
    """`cid:` references to the email's own images as `data:` URLs; any other `cid:` is left to
    fail (blocked like every other request)."""
    budget = MAX_IMAGES_BYTES
    urls: dict[str, str] = {}
    for content_id, data in images.items():
        mime = _image_mime(data)
        if mime is None or len(data) > MAX_IMAGE_BYTES or len(data) > budget:
            continue
        budget -= len(data)
        urls[content_id.lower()] = f"data:{mime};base64,{base64.b64encode(data).decode()}"

    def replace(match: re.Match[str]) -> str:
        return urls.get(match.group(1).lower(), match.group(0))

    return _CID.sub(replace, markup)


def _header(content: EmailContent) -> str:
    sender = content.from_name or ""
    if content.from_email:
        sender = f"{sender} <{content.from_email}>".strip()
    rows = [
        ("From", sender),
        ("Subject", content.subject or ""),
        ("Date", content.sent_at.strftime("%d %b %Y %H:%M UTC") if content.sent_at else ""),
    ]
    cells = "".join(
        f"<div><b>{label}:</b> {html.escape(value)}</div>" for label, value in rows if value
    )
    return (
        '<div style="font:12px sans-serif;color:#333;border-bottom:1px solid #ccc;'
        f'padding:0 0 8px;margin:0 0 12px">{cells}</div>'
    )


def build_page(content: EmailContent) -> str:
    """The HTML Chromium prints: CSP first, then the header, then the email."""
    if content.html:
        markup = _REFRESH.sub("", content.html[:MAX_HTML_CHARS])
        body = _inline_images(markup, content.images)
    elif content.plain:
        text = html.escape(content.plain[:MAX_HTML_CHARS])
        body = f'<pre style="white-space:pre-wrap;font:13px sans-serif">{text}</pre>'
    else:
        body = ""
    # A <meta> before <html> lands in the document's head, so the policy applies to all of it.
    return (
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'
        '<meta charset="utf-8">'
        f"{_header(content)}{body}"
    )


def _first_pages(pdf: bytes) -> bytes:
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        if doc.page_count <= MAX_PAGES:
            return pdf
        doc.select(list(range(MAX_PAGES)))
        return bytes(doc.tobytes(garbage=3, deflate=True))


def to_request(content: EmailContent) -> dict[str, object]:
    """The JSON the renderer takes: the text cut to the size it would be printed at, and only the
    images that fit the budget, base64-encoded."""
    images: dict[str, str] = {}
    budget = MAX_IMAGES_BYTES
    for content_id, data in content.images.items():
        if len(data) > MAX_IMAGE_BYTES or len(data) > budget:
            continue
        budget -= len(data)
        images[content_id] = base64.b64encode(data).decode()
    return {
        "html": content.html[:MAX_HTML_CHARS] if content.html else content.html,
        "plain": content.plain[:MAX_HTML_CHARS] if content.plain else content.plain,
        "from_name": content.from_name,
        "from_email": content.from_email,
        "subject": content.subject,
        "sent_at": content.sent_at.isoformat() if content.sent_at else None,
        "images": images,
    }


def render_email(
    content: EmailContent, url: str | None = None, client: httpx2.Client | None = None
) -> bytes:
    """The email as PDF bytes, rendered by the renderer service (`RENDERER_URL`). Raises
    `RenderError`."""
    if url is None:
        from app.config import get_settings

        url = str(get_settings().renderer_url)
    target = url.rstrip("/") + "/render"
    body = to_request(content)
    own = client is None
    http = client or httpx2.Client(timeout=CLIENT_TIMEOUT_SECONDS)
    try:
        for wait in (*CONNECT_RETRY_SECONDS, None):
            try:
                response = http.post(target, json=body)
                break
            except httpx2.ConnectError:
                if wait is None:
                    log.warning("email render failed: renderer unreachable")
                    raise RenderError("The email couldn't be rendered.") from None
                time.sleep(wait)
            except httpx2.HTTPError as exc:
                log.warning("email render failed: %s", type(exc).__name__)
                raise RenderError("The email couldn't be rendered.") from None
    finally:
        if own:
            http.close()
    if response.status_code != 200 or not response.content.startswith(b"%PDF"):
        log.warning("email render failed: renderer answered %s", response.status_code)
        raise RenderError("The email couldn't be rendered.")
    if len(response.content) > MAX_PDF_BYTES:
        raise RenderError("The rendered email is too large.")
    return response.content


def render_pdf(content: EmailContent, sandbox: bool = True) -> bytes:
    """The email as PDF bytes, at most `MAX_PAGES` pages, printed by headless Chromium. Runs in
    the renderer service; `sandbox` is off only in tests, which run as root. Raises
    `RenderError`."""
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import Route, sync_playwright

    def block(route: Route) -> None:
        route.abort("blockedbyclient")

    page_html = build_page(content)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, chromium_sandbox=sandbox)
            try:
                context = browser.new_context(
                    java_script_enabled=False,
                    offline=True,
                    service_workers="block",
                    accept_downloads=False,
                )
                context.set_default_timeout(TIMEOUT_MS)
                context.route("**/*", block)
                page = context.new_page()
                page.set_content(page_html, wait_until="load")
                if page.url != "about:blank":  # it navigated away: not the email any more
                    raise RenderError("The email navigated away while rendering.")
                page.emulate_media(media="screen")
                pdf = page.pdf(
                    format="A4",
                    print_background=True,
                    margin={"top": "10mm", "bottom": "10mm", "left": "10mm", "right": "10mm"},
                )
            finally:
                browser.close()
    except PlaywrightError as exc:
        log.warning("email render failed: %s", type(exc).__name__)
        raise RenderError("The email couldn't be rendered.") from None
    return _first_pages(pdf)

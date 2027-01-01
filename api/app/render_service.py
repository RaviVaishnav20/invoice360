"""The renderer service (S-36.8): prints an email to a PDF with headless Chromium.

It runs in a container of its own: a normal user, Chromium's sandbox on (with the seccomp profile
in infra/chromium-seccomp.json), no secrets, no volumes, and only an internal network that reaches
the workers, not the internet. So a Chromium bug hit by a hostile email reaches none of the app's
keys, files or database.

It reads no settings (the container has none). A worker sends `POST /render` with the JSON
`app.google.render.to_request` builds and gets the PDF back. Before it serves, it renders a small
email with the sandbox on (`python -m app.render_service check`): if the sandbox can't start, the
container stops with that message instead of rendering without it.
"""

import base64
import binascii
import datetime as dt
import logging
import sys
import threading

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.google.render import (
    MAX_HTML_CHARS,
    MAX_IMAGE_BYTES,
    MAX_IMAGES_BYTES,
    EmailContent,
    RenderError,
    render_pdf,
)

log = logging.getLogger(__name__)

# HTML of up to MAX_HTML_CHARS characters (up to 4 bytes each as UTF-8, more when JSON escapes
# them) and the images as base64: anything bigger is refused before it is read.
MAX_REQUEST_BYTES = 6 * MAX_HTML_CHARS + 2 * MAX_IMAGES_BYTES
MAX_IMAGES = 50
# Chromium instances at once; more requests wait.
CONCURRENCY = 2
_slots = threading.BoundedSemaphore(CONCURRENCY)


class RenderRequest(BaseModel):
    html: str | None = Field(default=None, max_length=MAX_HTML_CHARS)
    plain: str | None = Field(default=None, max_length=MAX_HTML_CHARS)
    from_name: str | None = Field(default=None, max_length=1000)
    from_email: str | None = Field(default=None, max_length=1000)
    subject: str | None = Field(default=None, max_length=2000)
    sent_at: dt.datetime | None = None
    images: dict[str, str] = Field(default_factory=dict, max_length=MAX_IMAGES)

    def __repr__(self) -> str:  # never shows the email
        return "RenderRequest()"

    def content(self) -> EmailContent:
        images: dict[str, bytes] = {}
        total = 0
        for content_id, encoded in self.images.items():
            try:
                data = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError):
                raise HTTPException(422, "An image isn't base64.") from None
            total += len(data)
            if len(data) > MAX_IMAGE_BYTES or total > MAX_IMAGES_BYTES:
                raise HTTPException(413, "The images are too large.")
            images[content_id] = data
        return EmailContent(
            html=self.html,
            plain=self.plain,
            from_name=self.from_name,
            from_email=self.from_email,
            subject=self.subject,
            sent_at=self.sent_at,
            images=images,
        )


app = FastAPI(title="Invoice 360 renderer", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def limit_body(request: Request, call_next):  # type: ignore[no-untyped-def]
    """Refuses a body without a length, or larger than MAX_REQUEST_BYTES, before reading it."""
    if request.method == "POST":
        length = request.headers.get("content-length")
        if length is None or not length.isdigit():
            return Response(status_code=411)
        if int(length) > MAX_REQUEST_BYTES:
            return Response(status_code=413)
    return await call_next(request)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/render")
def render(body: RenderRequest) -> Response:
    content = body.content()
    with _slots:
        try:
            pdf = render_pdf(content, sandbox=True)
        except RenderError as exc:
            raise HTTPException(422, str(exc)) from None
    return Response(pdf, media_type="application/pdf")


def check() -> int:
    """Renders a small email with the sandbox on; 0 when it worked."""
    sample = EmailContent(
        html="<p>Renderer check</p>",
        plain=None,
        from_name=None,
        from_email=None,
        subject="Check",
        sent_at=None,
        images={},
    )
    try:
        pdf = render_pdf(sample, sandbox=True)
    except RenderError:
        print(
            "Renderer check failed: Chromium couldn't start with its sandbox. The renderer "
            "service needs security_opt seccomp=infra/chromium-seccomp.json and a normal user "
            "(docs/setup/production.md).",
            file=sys.stderr,
        )
        return 1
    if not pdf.startswith(b"%PDF"):
        print("Renderer check failed: no PDF.", file=sys.stderr)
        return 1
    print("Renderer check OK: Chromium runs with its sandbox.")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["check"]:
        sys.exit(check())
    print("Usage: python -m app.render_service check", file=sys.stderr)
    sys.exit(2)

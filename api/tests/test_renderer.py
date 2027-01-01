"""The renderer service and the worker's client for it (S-36.8, review M11).

Chromium is replaced here; tests/test_mail_render.py prints real emails with it.
"""

import base64
import datetime as dt
import json

import httpx2
import pytest
from fastapi.testclient import TestClient

from app import render_service
from app.google import render
from app.google.render import EmailContent, RenderError, render_email, to_request

PDF = b"%PDF-1.7 rendered"
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 100


def content(html: str | None = "<p>Total AED 10</p>", images: dict[str, bytes] | None = None):  # type: ignore[no-untyped-def]
    return EmailContent(
        html=html,
        plain=None,
        from_name="Noon",
        from_email="orders@noon.com",
        subject="Your order",
        sent_at=dt.datetime(2026, 11, 12, 9, 30, tzinfo=dt.UTC),
        images=images or {},
    )


def client_for(handler) -> httpx2.Client:  # type: ignore[no-untyped-def]
    return httpx2.Client(transport=httpx2.MockTransport(handler))


# --- The worker's client ---


def test_the_email_goes_to_the_renderer_and_the_pdf_comes_back() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, content=PDF)

    pdf = render_email(
        content(images={"logo": PNG}), url="http://renderer:8080", client=client_for(handler)
    )
    assert pdf == PDF
    assert str(seen[0].url) == "http://renderer:8080/render"
    body = json.loads(seen[0].content)
    assert body["html"] == "<p>Total AED 10</p>"
    assert body["sent_at"] == "2026-11-12T09:30:00+00:00"
    assert base64.b64decode(body["images"]["logo"]) == PNG


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(500, content=b"boom"),
        httpx2.Response(422, json={"detail": "The email couldn't be rendered."}),
        httpx2.Response(200, content=b"<html>not a pdf</html>"),
    ],
)
def test_a_failed_render_is_a_render_error(answer: httpx2.Response) -> None:
    with pytest.raises(RenderError):
        render_email(content(), url="http://renderer:8080", client=client_for(lambda _: answer))


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr("app.google.render.time.sleep", slept.append)
    return slept


def test_a_slow_renderer_is_a_render_error_at_once(waits: list[float]) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow")

    with pytest.raises(RenderError):
        render_email(content(), url="http://renderer:8080", client=client_for(handler))
    assert waits == []


def test_a_renderer_that_is_starting_is_tried_again(waits: list[float]) -> None:
    tries: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        tries.append(1)
        if len(tries) < 3:
            raise httpx2.ConnectError("refused")
        return httpx2.Response(200, content=PDF)

    assert render_email(content(), url="http://renderer:8080", client=client_for(handler)) == PDF
    assert waits == list(render.CONNECT_RETRY_SECONDS[:2])


def test_an_unreachable_renderer_is_a_render_error_after_the_retries(waits: list[float]) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")

    with pytest.raises(RenderError):
        render_email(content(), url="http://renderer:8080", client=client_for(handler))
    assert waits == list(render.CONNECT_RETRY_SECONDS)


def test_text_and_images_are_cut_to_what_would_be_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(render, "MAX_HTML_CHARS", 10)
    monkeypatch.setattr(render, "MAX_IMAGE_BYTES", 150)
    monkeypatch.setattr(render, "MAX_IMAGES_BYTES", 200)
    big = b"\x89PNG" + b"\0" * 200
    body = to_request(content("x" * 50, images={"a": PNG, "b": PNG, "big": big}))
    assert body["html"] == "x" * 10
    images = body["images"]
    assert isinstance(images, dict) and set(images) == {"a"}


# --- The renderer service ---


@pytest.fixture
def renderer(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, list[tuple[EmailContent, bool]]]:
    calls: list[tuple[EmailContent, bool]] = []

    def fake(content: EmailContent, sandbox: bool = True) -> bytes:
        calls.append((content, sandbox))
        return PDF

    monkeypatch.setattr(render_service, "render_pdf", fake)
    return TestClient(render_service.app), calls


def test_the_renderer_prints_with_the_sandbox_on(renderer) -> None:  # type: ignore[no-untyped-def]
    client, calls = renderer
    response = client.post("/render", json=to_request(content(images={"logo": PNG})))
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content == PDF
    printed, sandbox = calls[0]
    assert sandbox is True
    assert printed.images == {"logo": PNG}
    assert printed.sent_at == dt.datetime(2026, 11, 12, 9, 30, tzinfo=dt.UTC)


def test_the_renderer_refuses_a_body_too_large_before_reading_it(renderer) -> None:  # type: ignore[no-untyped-def]
    client, calls = renderer
    response = client.post(
        "/render",
        content=b"{}",
        headers={
            "content-type": "application/json",
            "content-length": str(render_service.MAX_REQUEST_BYTES + 1),
        },
    )
    assert response.status_code == 413
    assert calls == []


def test_the_renderer_refuses_images_over_the_cap(renderer) -> None:  # type: ignore[no-untyped-def]
    client, calls = renderer
    big = base64.b64encode(b"\0" * (render.MAX_IMAGE_BYTES + 1)).decode()
    response = client.post("/render", json={**to_request(content()), "images": {"x": big}})
    assert response.status_code == 413
    assert calls == []


def test_the_renderer_refuses_images_that_arent_base64(renderer) -> None:  # type: ignore[no-untyped-def]
    client, _ = renderer
    response = client.post("/render", json={**to_request(content()), "images": {"x": "%%%"}})
    assert response.status_code == 422


def test_the_renderer_serves_no_docs(renderer) -> None:  # type: ignore[no-untyped-def]
    client, _ = renderer
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404


def test_a_failed_print_is_a_422(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(content: EmailContent, sandbox: bool = True) -> bytes:
        raise RenderError("The email couldn't be rendered.")

    monkeypatch.setattr(render_service, "render_pdf", fail)
    response = TestClient(render_service.app).post("/render", json=to_request(content()))
    assert response.status_code == 422


def test_the_start_check_fails_when_the_sandbox_cant_start(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(content: EmailContent, sandbox: bool = True) -> bytes:
        assert sandbox is True
        raise RenderError("The email couldn't be rendered.")

    monkeypatch.setattr(render_service, "render_pdf", fail)
    assert render_service.check() == 1
    assert "sandbox" in capsys.readouterr().err

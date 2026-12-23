# ruff: noqa: F811 - the fixtures imported from test_mail_review are used as parameters
"""The review screen's API (S-31.4, architecture §8.3): reopening the newest search, saving ticks,
the preview's text and attachment. Gmail is never called: `FakeGmail` answers instead."""

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.google import review
from app.google.oauth import GoogleError
from app.models import ConnectedAccount, MailMessage, User, UserRole
from tests.helpers import make_user, signed_in
from tests.test_mail_review import (  # noqa: F401 - fixtures used by name
    ACCESS,
    PLAIN_PDF,
    REFRESH,
    SECRET_BODY,
    FakeGmail,
    account,
    asha,
    asha_client,
    b64,
    ben,
    ben_client,
    clock,
    connect,
    gmail,
    page,
    search,
)


def rows(user_id: uuid.UUID, session_id: str) -> list[MailMessage]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(MailMessage)
                .where(MailMessage.session_id == uuid.UUID(session_id))
                .order_by(MailMessage.page_position)
            )
        )


def update(user_id: uuid.UUID, message_id: uuid.UUID, **values: Any) -> None:
    with user_session(user_id) as db:
        row = db.get(MailMessage, message_id)
        assert row is not None
        for name, value in values.items():
            setattr(row, name, value)
        db.commit()


# --- The newest search ---


def test_the_newest_search_is_reopened(
    gmail: FakeGmail, asha_client: TestClient, ben_client: TestClient, account: uuid.UUID
) -> None:
    assert asha_client.get("/mail/sessions/latest").status_code == 404
    search(asha_client, account)
    newest = search(asha_client, account, preset="travel")
    response = asha_client.get("/mail/sessions/latest")
    assert response.status_code == 200, response.text
    assert response.json()["id"] == newest["id"]
    assert ben_client.get("/mail/sessions/latest").status_code == 404


# --- Ticks ---


def test_ticks_are_saved_and_reported(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    first, second, third = rows(asha.id, session["id"])[:3]
    update(asha.id, second.id, ticked=True)

    response = asha_client.put(
        f"/mail/sessions/{session['id']}/ticks",
        json={"ticked": [str(first.id), str(third.id)], "unticked": [str(second.id)]},
    )
    assert response.status_code == 200, response.text
    assert set(response.json()["changed"]) == {str(first.id), str(second.id), str(third.id)}
    ticks = [m["ticked"] for m in page(asha_client, session["id"], 1)["messages"][:3]]
    assert ticks == [True, False, True]

    # Saying it again changes nothing.
    again = asha_client.put(
        f"/mail/sessions/{session['id']}/ticks", json={"ticked": [str(first.id)]}
    )
    assert again.json() == {"changed": []}


def test_only_a_groups_lead_can_be_ticked(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    # m003 has a PDF, so it leads a group of two receipts.
    _, m001, _, m003 = rows(asha.id, session["id"])[:4]
    label = {"kind": "receipt", "reason": "r", "confidence": "high"}
    update(asha.id, m001.id, group_key="PNR12345", ai_label=label)
    update(asha.id, m003.id, group_key="PNR12345", ai_label=label)
    url = f"/mail/sessions/{session['id']}/ticks"

    refused = asha_client.put(url, json={"ticked": [str(m001.id)]})
    assert refused.status_code == 409
    assert refused.json()["detail"] == "Only the first email of a group can be ticked."
    assert asha_client.put(url, json={"ticked": [str(m003.id)]}).status_code == 200
    assert asha_client.put(url, json={"unticked": [str(m001.id)]}).status_code == 200


def test_a_decided_email_keeps_its_tick(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    decided = rows(asha.id, session["id"])[0]
    update(asha.id, decided.id, decision="processed", ticked=True)
    response = asha_client.put(
        f"/mail/sessions/{session['id']}/ticks", json={"unticked": [str(decided.id)]}
    )
    assert response.status_code == 409
    assert rows(asha.id, session["id"])[0].ticked is True


def test_bad_tick_requests_are_refused(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    other = search(asha_client, connect(asha.id, "asha.work@gmail.com"))
    url = f"/mail/sessions/{session['id']}/ticks"
    mine = rows(asha.id, session["id"])[0].id
    elsewhere = rows(asha.id, other["id"])[0].id

    both = asha_client.put(url, json={"ticked": [str(mine)], "unticked": [str(mine)]})
    assert both.status_code == 409
    assert asha_client.put(url, json={"ticked": [str(uuid.uuid4())]}).status_code == 404
    # Another search's email isn't this one's.
    assert asha_client.put(url, json={"ticked": [str(elsewhere)]}).status_code == 404
    too_many = [str(uuid.uuid4()) for _ in range(101)]
    assert asha_client.put(url, json={"ticked": too_many}).status_code == 422
    split = {"ticked": too_many[:60], "unticked": too_many[60:]}
    assert asha_client.put(url, json=split).status_code == 422


# --- Preview: text ---


def test_the_preview_text_is_the_plain_body(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    plain, html = rows(asha.id, session["id"])[1], rows(asha.id, session["id"])[5]

    response = asha_client.get(f"/mail/messages/{plain.id}/body")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["subject"] == "Your invoice 1"
    assert body["from_email"] == "billing@shop1.ae"
    assert SECRET_BODY in body["body_text"]

    # An HTML-only email is shown as its text: no tags, no scripts.
    text = asha_client.get(f"/mail/messages/{html.id}/body").json()["body_text"]
    assert "Order #42" in text and "<" not in text and "x()" not in text

    update(asha.id, plain.id, body_text=None)
    assert asha_client.get(f"/mail/messages/{plain.id}/body").json()["body_text"] is None
    assert asha_client.get(f"/mail/messages/{uuid.uuid4()}/body").status_code == 404


# --- Preview: attachments ---


def test_a_pdf_attachment_is_read_from_gmail_when_asked(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    m003 = rows(asha.id, session["id"])[3]
    calls = len(gmail.urls)

    response = asha_client.get(f"/mail/messages/{m003.id}/attachments/0")
    assert response.status_code == 200, response.text
    assert response.content == PLAIN_PDF
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert len(gmail.urls) == calls + 1
    assert gmail.urls[-1].endswith("/m003/attachments/att003")
    assert asha_client.get(f"/mail/messages/{m003.id}/attachments/1").status_code == 404


def test_an_encrypted_pdf_isnt_fetched(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    m006 = rows(asha.id, session["id"])[6]
    calls = len(gmail.urls)
    response = asha_client.get(f"/mail/messages/{m006.id}/attachments/0")
    assert response.status_code == 409
    assert response.json()["detail"] == "This PDF is password protected."
    assert len(gmail.urls) == calls

    # Marked "not checked" but locked all the same (the fake sends LOCKED_PDF): refused once read.
    attachments = [dict(m006.attachments[0], encrypted=None)]
    update(asha.id, m006.id, attachments=attachments)
    assert asha_client.get(f"/mail/messages/{m006.id}/attachments/0").status_code == 409


def test_only_pdfs_and_images_are_served(
    gmail: FakeGmail,
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = search(asha_client, account)
    m003 = rows(asha.id, session["id"])[3]
    served: dict[str, bytes] = {
        "image/png": b"\x89PNG\r\n\x1a\n" + b"0" * 20,
        "image/jpeg": b"\xff\xd8\xff\xe0" + b"0" * 20,
    }
    for mime, data in served.items():
        monkeypatch.setattr(gmail, "get_json", _answer(data))
        response = asha_client.get(f"/mail/messages/{m003.id}/attachments/0")
        assert (response.status_code, response.headers["content-type"]) == (200, mime)
    for data in (b"<html><script>alert(1)</script></html>", b"<svg onload=x()>", b"MZ\x90\x00"):
        monkeypatch.setattr(gmail, "get_json", _answer(data))
        response = asha_client.get(f"/mail/messages/{m003.id}/attachments/0")
        assert response.status_code == 415


def _answer(data: bytes) -> Any:
    def get_json(url: str, bearer: str, max_bytes: int = 0) -> dict[str, Any]:
        assert bearer == ACCESS
        return {"size": len(data), "data": b64(data)}

    return get_json


def test_large_attachments_and_gmail_failures(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    m003 = rows(asha.id, session["id"])[3]
    url = f"/mail/messages/{m003.id}/attachments/0"
    big = [dict(m003.attachments[0], size=review.MAX_PDF_CHECK_BYTES + 1)]
    update(asha.id, m003.id, attachments=big)
    assert asha_client.get(url).status_code == 413

    update(asha.id, m003.id, attachments=m003.attachments)
    gmail.errors = [GoogleError("gone", status=404)]  # not retried
    response = asha_client.get(url)
    assert response.status_code == 502
    assert response.json()["detail"] == "Gmail couldn't send this attachment. Try again."

    # Google failing to refresh the token (not a refusal) fails the same way.
    gmail.refresh_error = GoogleError("down", status=503)
    response = asha_client.get(url)
    assert response.status_code == 502
    assert response.json()["detail"] == "Gmail couldn't send this attachment. Try again."


def test_an_account_needing_reconnect_cant_preview(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    m003 = rows(asha.id, session["id"])[3]
    with user_session(asha.id) as db:
        row = db.get(ConnectedAccount, account)
        assert row is not None
        row.status = "needs_reconnect"
        db.commit()
    response = asha_client.get(f"/mail/messages/{m003.id}/attachments/0")
    assert response.status_code == 409
    assert "Reconnect" in response.json()["detail"]


def test_sniff() -> None:
    assert review.sniff(PLAIN_PDF) == "application/pdf"
    assert review.sniff(b"\r\n%PDF-1.7") == "application/pdf"
    assert review.sniff(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert review.sniff(b"GIF89a....") == "image/gif"
    assert review.sniff(b"<!doctype html>") is None


# --- Privacy ---


def test_another_user_cant_reach_the_screens_data(
    gmail: FakeGmail,
    asha: User,
    asha_client: TestClient,
    ben: User,
    ben_client: TestClient,
    account: uuid.UUID,
) -> None:
    session = search(asha_client, account)
    m003 = rows(asha.id, session["id"])[3]
    assert (
        ben_client.put(
            f"/mail/sessions/{session['id']}/ticks", json={"ticked": [str(m003.id)]}
        ).status_code
        == 404
    )
    assert ben_client.get(f"/mail/messages/{m003.id}/body").status_code == 404
    assert ben_client.get(f"/mail/messages/{m003.id}/attachments/0").status_code == 404

    # Nor through a search of Ben's own.
    ben_session = search(ben_client, connect(ben.id, "ben.gmail@gmail.com"))
    response = ben_client.put(
        f"/mail/sessions/{ben_session['id']}/ticks", json={"ticked": [str(m003.id)]}
    )
    assert response.status_code == 404
    assert rows(asha.id, session["id"])[3].ticked is False


def test_an_admin_viewing_as_the_user_is_refused(
    gmail: FakeGmail, db: Session, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    m003 = rows(asha.id, session["id"])[3]
    make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)
    with signed_in("root@example.com") as admin_client:
        started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
        assert started.status_code == 200, started.text
        assert admin_client.get("/mail/sessions/latest").status_code == 403
        ticks = admin_client.put(
            f"/mail/sessions/{session['id']}/ticks", json={"ticked": [str(m003.id)]}
        )
        assert ticks.status_code == 403
        assert admin_client.get(f"/mail/messages/{m003.id}/body").status_code == 403
        assert admin_client.get(f"/mail/messages/{m003.id}/attachments/0").status_code == 403


def test_previews_log_no_content(
    gmail: FakeGmail,
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    session = search(asha_client, account)
    m003 = rows(asha.id, session["id"])[3]
    caplog.set_level("DEBUG", logger="app")
    asha_client.get(f"/mail/messages/{m003.id}/body")
    asha_client.get(f"/mail/messages/{m003.id}/attachments/0")
    for secret in (SECRET_BODY, "Your invoice", "invoice-3", ACCESS, REFRESH):
        assert secret not in caplog.text

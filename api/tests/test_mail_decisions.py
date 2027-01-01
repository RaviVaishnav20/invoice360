# ruff: noqa: F811 - the fixtures imported from test_mail_review are used as parameters
"""Gmail review: decisions, sender rules and the next page (S-31.5, architecture §8.3).

Gmail and the AI quick read are never called: `FakeGmail` and the recorded (empty) quick read
answer instead. Sender `Shop N <Billing@ShopN.ae>` sends message `mNNN` unless a test changes it.
"""

import logging
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.config import APP_ADMIN_ROLE
from app.db import get_engine, user_session
from app.llm.base import LLMProviderError
from app.models import MailMessage, MailReviewSession, SenderRule, User, UserRole
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.pipeline_helpers import fake_email_label
from tests.test_mail_review import (  # noqa: F401 - fixtures used by name
    SECRET_BODY,
    FakeGmail,
    account,
    asha,
    asha_client,
    ben,
    ben_client,
    clock,
    connect,
    gmail,
    gmail_auth,
    load_ahead,
    page,
    search,
)


def rows(user_id: uuid.UUID, session_id: str, page_no: int = 1) -> list[MailMessage]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(MailMessage)
                .where(
                    MailMessage.session_id == uuid.UUID(session_id),
                    MailMessage.page_no == page_no,
                )
                .order_by(MailMessage.page_position)
            )
        )


def by_gmail_id(user_id: uuid.UUID, gmail_id: str) -> MailMessage:
    with user_session(user_id) as db:
        row = db.scalars(select(MailMessage).where(MailMessage.gmail_message_id == gmail_id)).one()
        db.expunge(row)
        return row


def decide(
    client: TestClient, session_id: str, action: str, ids: list[uuid.UUID]
) -> dict[str, Any]:
    response = client.post(
        f"/mail/sessions/{session_id}/decisions",
        json={"action": action, "ids": [str(i) for i in ids]},
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def send_as(gmail: FakeGmail, index: int, sender: str) -> None:
    """Make message `index` come from `sender`."""
    headers = gmail.messages[index]["payload"]["headers"]
    headers[0] = {"name": "From", "value": sender}
    headers[:] = [h for h in headers if h["name"] != "Authentication-Results"]
    headers.append(gmail_auth(sender))


# --- Process, skip, undo ---


def test_processing_and_skipping_decide_the_emails_and_drop_their_text(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    _, m0, m1, m2 = rows(asha.id, session["id"])[:4]  # m000's body is HTML
    assert m0.body_text and SECRET_BODY in m0.body_text

    assert decide(asha_client, session["id"], "process", [m0.id]) == {"changed": [str(m0.id)]}
    skipped = decide(asha_client, session["id"], "skip", [m1.id, m2.id])
    assert set(skipped["changed"]) == {str(m1.id), str(m2.id)}

    _, p0, p1, p2 = rows(asha.id, session["id"])[:4]
    assert (p0.decision, p0.decided_by, p0.ticked, p0.body_text) == (
        "processed",
        "user",
        True,
        None,
    )
    assert (p1.decision, p1.decided_by, p1.ticked, p1.body_text) == ("skipped", "user", False, None)
    assert p0.decided_at is not None and p2.decision == "skipped"

    shown = page(asha_client, session["id"], 1)["messages"][1:4]
    assert [m["decision"] for m in shown] == ["processed", "skipped", "skipped"]
    assert [m["decided_by"] for m in shown] == ["user", "user", "user"]


def test_a_skip_can_be_undone_but_a_process_cant(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    m0, m1 = rows(asha.id, session["id"])[:2]
    decide(asha_client, session["id"], "process", [m0.id])
    decide(asha_client, session["id"], "skip", [m1.id])

    assert decide(asha_client, session["id"], "unskip", [m1.id]) == {"changed": [str(m1.id)]}
    back = rows(asha.id, session["id"])[1]
    assert (back.decision, back.decided_by, back.decided_at, back.ticked) == (
        None,
        None,
        None,
        False,
    )

    refused = asha_client.post(
        f"/mail/sessions/{session['id']}/decisions", json={"action": "unskip", "ids": [str(m0.id)]}
    )
    assert refused.status_code == 409
    assert refused.json()["detail"] == "Only a skipped email can be brought back."


def test_skipped_emails_dont_come_back_in_a_new_search(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    first = search(asha_client, account)
    m0, m1 = rows(asha.id, first["id"])[:2]
    decide(asha_client, first["id"], "skip", [m0.id])
    decide(asha_client, first["id"], "process", [m1.id])

    again = search(asha_client, account, preset="travel")  # Gmail lists the same emails
    shown = page(asha_client, again["id"], 1)["messages"]
    assert [m["decision"] for m in shown[:2]] == ["skipped", "processed"]
    assert by_gmail_id(asha.id, "m000").body_text is None  # not cached again
    # Its import hasn't run yet, so it isn't "already imported" (REVIEW H3).
    assert shown[1]["import_status"] == "queued"
    assert "already_imported" not in shown[1]["markers"]


def test_decided_emails_arent_sent_to_the_quick_read(
    gmail: FakeGmail,
    monkeypatch: pytest.MonkeyPatch,
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
) -> None:
    first = search(asha_client, account)
    m0 = rows(asha.id, first["id"])[0]
    decide(asha_client, first["id"], "skip", [m0.id])

    router = fake_email_label(monkeypatch)
    search(asha_client, account, preset="travel")
    sent = str(router.requests[-1]["messages"])
    assert "Your invoice 1" in sent
    assert "Your invoice 0" not in sent


def test_bad_decisions_are_refused(
    gmail: FakeGmail,
    asha: User,
    asha_client: TestClient,
    ben: User,
    ben_client: TestClient,
    account: uuid.UUID,
) -> None:
    session = search(asha_client, account)
    m0, m1, _, m3 = rows(asha.id, session["id"])[:4]
    url = f"/mail/sessions/{session['id']}/decisions"

    # A group's other email can't be processed; its lead can.
    label = {"kind": "receipt", "reason": "r", "confidence": "high"}
    with user_session(asha.id) as db:
        for row_id in (m1.id, m3.id):
            row = db.get(MailMessage, row_id)
            assert row is not None
            row.group_key, row.ai_label = "PNR12345", label
        db.commit()
    member = asha_client.post(url, json={"action": "process", "ids": [str(m1.id)]})
    assert member.status_code == 409
    assert member.json()["detail"] == "Only the first email of a group can be processed."
    assert rows(asha.id, session["id"])[1].decision is None
    # ...but it can be skipped.
    assert asha_client.post(url, json={"action": "skip", "ids": [str(m1.id)]}).status_code == 200

    # Deciding twice.
    decide(asha_client, session["id"], "process", [m0.id])
    twice = asha_client.post(url, json={"action": "skip", "ids": [str(m0.id)]})
    assert twice.status_code == 409

    # Unknown action, no ids, too many ids, an id from elsewhere.
    assert asha_client.post(url, json={"action": "delete", "ids": [str(m3.id)]}).status_code == 422
    assert asha_client.post(url, json={"action": "skip", "ids": []}).status_code == 422
    many = [str(uuid.uuid4()) for _ in range(101)]
    assert asha_client.post(url, json={"action": "skip", "ids": many}).status_code == 422
    stranger = asha_client.post(url, json={"action": "skip", "ids": [str(uuid.uuid4())]})
    assert stranger.status_code == 404

    # Ben can't decide about Asha's emails, nor see her search.
    ben_url = f"/mail/sessions/{session['id']}/decisions"
    assert ben_client.post(ben_url, json={"action": "skip", "ids": [str(m3.id)]}).status_code == 404


# --- Sender rules ---


def test_always_skip_hides_the_senders_emails_now_and_on_later_pages(
    load_ahead: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    send_as(load_ahead, 70, "Shop 0 <billing@shop0.ae>")  # on page 2
    send_as(load_ahead, 110, "Shop 0 <BILLING@SHOP0.AE>")  # on page 3
    session = search(asha_client, account)  # page 2 is loaded ahead

    response = asha_client.put(
        "/mail/sender-rules", json={"sender": " Billing@Shop0.ae ", "rule": "always_skip"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["rule"]["sender"] == "billing@shop0.ae"
    assert body["rule"]["rule"] == "always_skip"
    m000, m070 = by_gmail_id(asha.id, "m000"), by_gmail_id(asha.id, "m070")
    assert set(body["changed"]) == {str(m000.id), str(m070.id)}
    for row in (m000, m070):
        assert (row.decision, row.decided_by, row.ticked, row.body_text) == (
            "skipped",
            "sender_rule",
            False,
            None,
        )

    # Page 3 is saved after the rule: its email from the sender comes in already skipped.
    asha_client.post(f"/mail/sessions/{session['id']}/advance")
    m110 = by_gmail_id(asha.id, "m110")
    assert (m110.decision, m110.decided_by, m110.body_text) == ("skipped", "sender_rule", None)
    assert by_gmail_id(asha.id, "m111").decision is None

    listed = asha_client.get("/mail/sender-rules").json()
    assert [(r["sender"], r["rule"]) for r in listed] == [("billing@shop0.ae", "always_skip")]


def test_removing_always_skip_brings_back_only_what_it_skipped(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    send_as(gmail, 1, "Shop 0 <billing@shop0.ae>")
    session = search(asha_client, account)
    m0, m1 = rows(asha.id, session["id"])[:2]
    decide(asha_client, session["id"], "skip", [m1.id])  # skipped by hand first
    rule = asha_client.put(
        "/mail/sender-rules", json={"sender": "billing@shop0.ae", "rule": "always_skip"}
    ).json()
    assert rule["changed"] == [str(m0.id)]

    removed = asha_client.delete(f"/mail/sender-rules/{rule['rule']['id']}")
    assert removed.status_code == 200, removed.text
    assert removed.json() == {"brought_back": [str(m0.id)]}
    back0, back1 = rows(asha.id, session["id"])[:2]
    assert back0.decision is None
    assert (back1.decision, back1.decided_by) == ("skipped", "user")
    assert asha_client.get("/mail/sender-rules").json() == []


def test_always_process_ticks_the_senders_emails_now_and_on_later_pages(
    load_ahead: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    send_as(load_ahead, 60, "Shop 2 <billing@shop2.ae>")  # page 2
    send_as(load_ahead, 120 - 1, "Shop 2 <billing@shop2.ae>")  # page 3
    session = search(asha_client, account)
    assert not any(r.ticked for r in rows(asha.id, session["id"]))  # the quick read ticks nothing

    response = asha_client.put(
        "/mail/sender-rules", json={"sender": "billing@shop2.ae", "rule": "always_process"}
    )
    assert response.status_code == 200, response.text
    m002, m060 = by_gmail_id(asha.id, "m002"), by_gmail_id(asha.id, "m060")
    assert set(response.json()["changed"]) == {str(m002.id), str(m060.id)}
    assert m002.ticked and m060.ticked and m002.decision is None

    asha_client.post(f"/mail/sessions/{session['id']}/advance")  # page 3 loads ahead
    assert by_gmail_id(asha.id, "m119").ticked is True
    assert by_gmail_id(asha.id, "m118").ticked is False

    # Changing the rule to "Always skip" replaces it.
    again = asha_client.put(
        "/mail/sender-rules", json={"sender": "billing@shop2.ae", "rule": "always_skip"}
    )
    assert again.json()["rule"]["id"] == response.json()["rule"]["id"]
    assert by_gmail_id(asha.id, "m002").decision == "skipped"


def test_always_process_doesnt_tick_an_email_the_user_already_has(
    gmail: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    m0 = rows(asha.id, session["id"])[0]
    with user_session(asha.id) as db:
        row = db.get(MailMessage, m0.id)
        assert row is not None
        row.markers = ["matches_invoice"]
        db.commit()
    response = asha_client.put(
        "/mail/sender-rules", json={"sender": "billing@shop0.ae", "rule": "always_process"}
    )
    assert response.json()["changed"] == []


@pytest.mark.parametrize("sender", ["", "billing", "@shop.ae", "billing@shop", "a b@shop.ae"])
def test_a_rule_needs_an_email_address(
    gmail: FakeGmail, asha_client: TestClient, sender: str
) -> None:
    response = asha_client.put("/mail/sender-rules", json={"sender": sender, "rule": "always_skip"})
    assert response.status_code == 422


def test_a_rule_kind_must_be_known(gmail: FakeGmail, asha_client: TestClient) -> None:
    response = asha_client.put("/mail/sender-rules", json={"sender": "a@b.ae", "rule": "sometimes"})
    assert response.status_code == 422


# --- The next page, loaded ahead ---


def test_the_next_page_is_loaded_ahead_and_shown_at_once(
    load_ahead: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    # Page 1 is in view; page 2 was loaded (and read) in the background.
    assert (session["current_page"], session["page_no"]) == (1, 2)
    assert len(load_ahead.lists) == 2
    first = page(asha_client, session["id"], 1)
    assert (first["reviewed"], first["label_status"]) == (50, "done")
    assert first["session"]["estimate"] == 127

    moved = asha_client.post(f"/mail/sessions/{session['id']}/advance")
    assert moved.status_code == 200, moved.text
    # Page 2 is in view; page 3 (the last, 20 emails) loaded ahead.
    assert (moved.json()["current_page"], moved.json()["page_no"]) == (2, 3)
    assert page(asha_client, session["id"], 2)["reviewed"] == 100
    assert asha_client.get("/mail/sessions/latest").json()["current_page"] == 2

    last = asha_client.post(f"/mail/sessions/{session['id']}/advance").json()
    assert (last["current_page"], last["page_no"], last["has_more"]) == (3, 3, False)
    assert page(asha_client, session["id"], 3)["reviewed"] == 120
    assert len(load_ahead.lists) == 3

    beyond = asha_client.post(f"/mail/sessions/{session['id']}/advance")
    assert beyond.status_code == 409
    assert beyond.json()["detail"] == "The next page isn't loaded yet."


# --- Going back (S-34.15) ---


def test_going_back_and_forward_shows_saved_pages_without_asking_gmail(
    load_ahead: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    sid = session["id"]
    asha_client.post(f"/mail/sessions/{sid}/advance")  # page 2 in view
    page_two = [m["id"] for m in page(asha_client, sid, 2)["messages"]]
    m0 = rows(asha.id, sid, 2)[0]
    decide(asha_client, sid, "skip", [m0.id])
    on_three = asha_client.post(f"/mail/sessions/{sid}/advance").json()
    assert (on_three["current_page"], on_three["page_no"]) == (3, 3)
    calls, saved = len(load_ahead.urls), len(load_ahead.lists)

    back = asha_client.post(f"/mail/sessions/{sid}/back")
    assert back.status_code == 200, back.text
    assert (back.json()["current_page"], back.json()["page_no"]) == (2, 3)
    assert asha_client.get("/mail/sessions/latest").json()["current_page"] == 2
    shown = page(asha_client, sid, 2)
    assert [m["id"] for m in shown["messages"]] == page_two
    assert shown["messages"][0]["decision"] == "skipped"  # as it was saved
    # A decision there can still be changed.
    assert decide(asha_client, sid, "unskip", [m0.id]) == {"changed": [str(m0.id)]}
    assert page(asha_client, sid, 2)["messages"][0]["decision"] is None

    assert asha_client.post(f"/mail/sessions/{sid}/back").json()["current_page"] == 1
    forward = asha_client.post(f"/mail/sessions/{sid}/advance").json()
    assert (forward["current_page"], forward["page_no"], forward["status"]) == (2, 3, "ready")
    assert asha_client.post(f"/mail/sessions/{sid}/advance").json()["current_page"] == 3

    assert (len(load_ahead.urls), len(load_ahead.lists)) == (calls, saved)  # no Gmail call
    with user_session(asha.id) as db:
        count = db.scalar(
            select(func.count())
            .select_from(MailMessage)
            .where(MailMessage.session_id == uuid.UUID(sid))
        )
    assert count == 120  # no email saved twice


def test_going_back_keeps_loading_ahead_until_the_newest_page_is_in_view(
    load_ahead: FakeGmail, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    sid = session["id"]
    asha_client.post(f"/mail/sessions/{sid}/advance")  # page 2 in view, page 3 loaded ahead
    asha_client.post(f"/mail/sessions/{sid}/back")
    assert len(load_ahead.lists) == 3
    moved = asha_client.post(f"/mail/sessions/{sid}/advance").json()
    assert (moved["current_page"], moved["page_no"]) == (2, 3)
    assert len(load_ahead.lists) == 3  # page 3 was already saved: nothing more to ask


def test_going_back_on_the_first_page_is_refused(
    load_ahead: FakeGmail, asha_client: TestClient, ben_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    refused = asha_client.post(f"/mail/sessions/{session['id']}/back")
    assert refused.status_code == 409
    assert refused.json()["detail"] == "This is the first page."
    assert asha_client.get("/mail/sessions/latest").json()["current_page"] == 1
    assert ben_client.post(f"/mail/sessions/{session['id']}/back").status_code == 404


def test_a_page_isnt_loaded_ahead_until_the_page_in_view_is_read(
    load_ahead: FakeGmail, asha: User
) -> None:
    from app.google import review

    account_id = connect(asha.id)
    with user_session(asha.id) as db:
        row = MailReviewSession(
            user_id=asha.id,
            connected_account_id=account_id,
            preset="all_bills",
            date_range="12m",
            query="invoice",
            status="ready",
            page_no=1,
            current_page=1,
            next_page_token="page-50",  # noqa: S106
            label_status="pending",
        )
        db.add(row)
        db.commit()
        session_id = row.id
    assert review.keep_ahead(asha.id, session_id) is False
    with user_session(asha.id) as db:
        found = db.get(MailReviewSession, session_id)
        assert found is not None
        found.label_status = "done"
        db.commit()
    assert review.keep_ahead(asha.id, session_id) is True
    with user_session(asha.id) as db:
        found = db.get(MailReviewSession, session_id)
        assert found is not None and found.status == "loading"
    assert review.keep_ahead(asha.id, session_id) is False  # already on its way


def test_an_older_pages_quick_read_is_reported_from_its_emails(
    load_ahead: FakeGmail,
    monkeypatch: pytest.MonkeyPatch,
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
) -> None:
    fake_email_label(monkeypatch, LLMProviderError("Claude returned HTTP 503", status_code=503))
    session = search(asha_client, account)
    assert session["page_no"] == 2
    assert page(asha_client, session["id"], 1)["label_status"] == "failed"
    assert page(asha_client, session["id"], 2)["label_status"] == "failed"


# --- Privacy ---


def _make_rule(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    row = SenderRule(user_id=user_id, sender=f"x{uuid.uuid4().hex[:6]}@shop.ae", rule="always_skip")
    db.add(row)
    db.flush()
    return row.id


def test_sender_rules_are_isolated(clean_state: None) -> None:
    assert_isolated("sender_rules", _make_rule)


def test_app_admin_has_no_access_to_sender_rules(asha: User) -> None:
    with get_engine().connect() as conn, conn.begin():
        conn.execute(text(f"SET LOCAL ROLE {APP_ADMIN_ROLE}"))
        with pytest.raises(ProgrammingError, match="permission denied"):
            conn.execute(text("SELECT 1 FROM sender_rules"))


def test_another_user_cant_see_or_remove_a_rule(
    gmail: FakeGmail, asha_client: TestClient, ben_client: TestClient
) -> None:
    rule = asha_client.put(
        "/mail/sender-rules", json={"sender": "a@shop.ae", "rule": "always_skip"}
    ).json()["rule"]
    assert ben_client.get("/mail/sender-rules").json() == []
    assert ben_client.delete(f"/mail/sender-rules/{rule['id']}").status_code == 404
    assert len(asha_client.get("/mail/sender-rules").json()) == 1


def test_an_admin_viewing_as_the_user_is_refused(
    gmail: FakeGmail, db: Session, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    m0 = rows(asha.id, session["id"])[0]
    make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)
    with signed_in("root@example.com") as admin_client:
        started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
        assert started.status_code == 200, started.text
        decided = admin_client.post(
            f"/mail/sessions/{session['id']}/decisions",
            json={"action": "skip", "ids": [str(m0.id)]},
        )
        assert decided.status_code == 403
        assert admin_client.post(f"/mail/sessions/{session['id']}/advance").status_code == 403
        assert admin_client.post(f"/mail/sessions/{session['id']}/back").status_code == 403
        assert admin_client.get("/mail/sender-rules").status_code == 403
        put = admin_client.put(
            "/mail/sender-rules", json={"sender": "a@b.ae", "rule": "always_skip"}
        )
        assert put.status_code == 403


def test_decisions_and_rules_log_no_sender_or_content(
    gmail: FakeGmail,
    caplog: pytest.LogCaptureFixture,
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
) -> None:
    caplog.set_level(logging.DEBUG)
    session = search(asha_client, account)
    m0 = rows(asha.id, session["id"])[0]
    decide(asha_client, session["id"], "skip", [m0.id])
    asha_client.put(
        "/mail/sender-rules", json={"sender": "billing@shop0.ae", "rule": "always_skip"}
    )
    for record in caplog.records:
        message = record.getMessage().lower()
        assert "shop0" not in message and SECRET_BODY.lower() not in message

# ruff: noqa: F811 - the fixtures imported from test_mail_review and test_mail_import are used
"""A failed Gmail import is shown, can be tried again, and is retried by the sync (REVIEW H3).

The "processed" decision is saved before the import runs. Only an email whose import is `done` is
"Already imported"; one that failed says so with its reason, the user can try it again, and the
5-minute sync tries it again by itself (`importing.retry_failed`) unless the failure is final or
it has failed `MAX_IMPORT_ATTEMPTS` times. An import whose job was lost (`queued` for half an
hour) is queued again too.
"""

import datetime as dt
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import user_session
from app.google import importing, review, sync, tasks
from app.google.oauth import GoogleError
from app.models import MailMessage, User
from tests.test_mail_import import (  # noqa: F401 - fixtures used by name
    FakeRender,
    ImportGmail,
    by_gmail,
    documents,
    importer,
    page_rows,
    process,
)
from tests.test_mail_review import (  # noqa: F401 - fixtures used by name
    account,
    asha,
    asha_client,
    clock,
    gmail,
    page,
    search,
)

Importer = tuple[ImportGmail, FakeRender, list[uuid.UUID]]


def failed_import(
    importer: Importer, client: TestClient, user: User, session_id: str, gmail_id: str
) -> MailMessage:
    """Process one email while Gmail answers 400: its import fails."""
    fake, _, _ = importer
    fake.errors = [GoogleError("bad request", status=400)]
    process(client, session_id, [by_gmail(page_rows(user.id, session_id))[gmail_id].id])
    fake.errors = []
    row = by_gmail(page_rows(user.id, session_id))[gmail_id]
    assert (row.decision, row.import_status, row.import_error) == (
        "processed",
        "failed",
        review.GMAIL_FAILED,
    )
    return row


def message_out(client: TestClient, session_id: str, gmail_id: str) -> dict[str, Any]:
    messages = page(client, session_id, 1)["messages"]
    return dict(next(m for m in messages if m["gmail_message_id"] == gmail_id))


def set_import(user: User, message_id: uuid.UUID, **values: Any) -> None:
    sets = ", ".join(f"{k} = :{k}" for k in values)
    with user_session(user.id) as db:
        query = text(f"UPDATE mail_messages SET {sets} WHERE id = :id")  # noqa: S608 - test names
        db.execute(query, {**values, "id": message_id})
        db.commit()


def ago(minutes: int) -> dt.datetime:
    return dt.datetime.now(dt.UTC) - dt.timedelta(minutes=minutes)


# --- the label and the API ------------------------------------------------------------------


def test_only_an_imported_email_is_labelled_already_imported(
    importer: Importer, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    first = search(asha_client, account)
    process(asha_client, first["id"], [by_gmail(page_rows(asha.id, first["id"]))["m000"].id])
    failed_import(importer, asha_client, asha, first["id"], "m003")

    again = search(asha_client, account)  # the same emails, found by a later search

    done = message_out(asha_client, again["id"], "m000")
    assert "already_imported" in done["markers"]
    assert (done["import_status"], done["import_error"]) == ("done", None)
    failed = message_out(asha_client, again["id"], "m003")
    assert "already_imported" not in failed["markers"]
    assert (failed["import_status"], failed["import_error"]) == ("failed", review.GMAIL_FAILED)


def test_the_label_follows_the_import_on_the_same_page(
    importer: Importer, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    assert message_out(asha_client, session["id"], "m000")["import_status"] is None
    process(asha_client, session["id"], [by_gmail(page_rows(asha.id, session["id"]))["m000"].id])

    out = message_out(asha_client, session["id"], "m000")

    assert out["import_status"] == "done"
    assert "already_imported" in out["markers"]


# --- trying again by hand -------------------------------------------------------------------


def test_a_failed_import_can_be_tried_again(
    importer: Importer, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    row = failed_import(importer, asha_client, asha, session["id"], "m003")
    assert documents(asha.id) == []

    process(asha_client, session["id"], [row.id])

    after = by_gmail(page_rows(asha.id, session["id"]))["m003"]
    assert (after.import_status, after.import_error) == ("done", None)
    assert len(documents(asha.id)) == 2  # its PDF and its image


def test_an_email_imported_or_skipped_still_cant_be_processed_again(
    importer: Importer, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    rows = by_gmail(page_rows(asha.id, session["id"]))
    process(asha_client, session["id"], [rows["m000"].id])
    skip = asha_client.post(
        f"/mail/sessions/{session['id']}/decisions",
        json={"action": "skip", "ids": [str(rows["m001"].id)]},
    )
    assert skip.status_code == 200

    for row in (rows["m000"], rows["m001"]):
        response = asha_client.post(
            f"/mail/sessions/{session['id']}/decisions",
            json={"action": "process", "ids": [str(row.id)]},
        )
        assert response.status_code == 409
    assert len(documents(asha.id)) == 1


# --- trying again by itself -----------------------------------------------------------------


def test_the_sync_tries_a_failed_import_again(
    importer: Importer,
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = search(asha_client, account)
    row = failed_import(importer, asha_client, asha, session["id"], "m003")
    monkeypatch.setattr(sync, "sync_account", lambda *a, **k: sync.SyncResult(skipped="locked"))

    tasks.sync_account_task(str(asha.id), str(account))

    after = by_gmail(page_rows(asha.id, session["id"]))["m003"]
    assert (after.id, after.import_status) == (row.id, "done")
    assert len(documents(asha.id)) == 2


def test_final_failures_and_imports_tried_enough_are_left_alone(
    importer: Importer, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    session = search(asha_client, account)
    rows = by_gmail(page_rows(asha.id, session["id"]))
    gone, no_statement, tired, retry = (rows[g] for g in ("m000", "m001", "m002", "m003"))
    for row in (gone, no_statement, tired, retry):
        failed_import(importer, asha_client, asha, session["id"], row.gmail_message_id)
    set_import(asha, gone.id, import_error=importing.GONE)
    set_import(asha, no_statement.id, import_error=importing.NO_STATEMENT)
    set_import(asha, tired.id, import_attempts=importing.MAX_IMPORT_ATTEMPTS)

    assert importing.retry_failed(asha.id, account) == [retry.id]


def test_an_import_whose_job_was_lost_is_queued_again(
    importer: Importer,
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = search(asha_client, account)
    rows = by_gmail(page_rows(asha.id, session["id"]))
    monkeypatch.setattr(tasks.import_messages_task, "apply_async", lambda *a, **k: None)  # lost
    process(asha_client, session["id"], [rows["m000"].id, rows["m001"].id])
    set_import(asha, rows["m000"].id, updated_at=ago(31))
    set_import(asha, rows["m001"].id, updated_at=ago(5))  # may still be on its way

    assert importing.retry_failed(asha.id, account) == [rows["m000"].id]


def test_a_retry_counts_as_an_attempt_and_trying_by_hand_starts_again(
    importer: Importer, asha: User, asha_client: TestClient, account: uuid.UUID
) -> None:
    fake, _, _ = importer
    session = search(asha_client, account)
    row = failed_import(importer, asha_client, asha, session["id"], "m003")
    assert row.import_attempts == 1

    fake.errors = [GoogleError("bad request", status=400)]
    tasks.queue_import(asha.id, importing.retry_failed(asha.id, account))
    assert by_gmail(page_rows(asha.id, session["id"]))["m003"].import_attempts == 2

    fake.errors = [GoogleError("bad request", status=400)]
    process(asha_client, session["id"], [row.id])
    assert by_gmail(page_rows(asha.id, session["id"]))["m003"].import_attempts == 1


def test_an_imported_email_whose_invoice_was_deleted_isnt_imported_again(
    importer: Importer,
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deleting a duplicate invoice from Gmail (the invoice page's Delete) is for good: the sync
    doesn't bring it back."""
    session = search(asha_client, account)
    process(asha_client, session["id"], [by_gmail(page_rows(asha.id, session["id"]))["m000"].id])
    (imported,) = documents(asha.id)
    assert asha_client.delete(f"/documents/{imported.id}").status_code == 204
    monkeypatch.setattr(sync, "sync_account", lambda *a, **k: sync.SyncResult(skipped="locked"))

    tasks.sync_account_task(str(asha.id), str(account))

    assert documents(asha.id) == []
    assert importing.retry_failed(asha.id, account) == []
    after = message_out(asha_client, search(asha_client, account)["id"], "m000")
    assert after["import_status"] == "done"
    assert "already_imported" in after["markers"]

# ruff: noqa: F811 - the fixtures imported from other test modules are used as parameters
"""Log review (S-33.5, architecture §15): run every flow that handles secrets or personal data, on
fixtures, with every logger at DEBUG, then scan everything logged or printed for card numbers,
email addresses, passwords and tokens. Everything sent to the AI on the way is checked for the
passwords and tokens too (architecture §15: never sent to the AI).

The flows: signing in (a wrong password, then the right one), a receipt through the whole pipeline,
a locked statement opened with a typed and saved password, an upload token made and used, a Gmail
search whose emails are processed into documents, and a Google account connected (authorization
code, access and refresh tokens). Nothing real is called: the fakes are the ones the flows' own
tests use.
"""

import logging
import re
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.db import user_session
from app.google import importing, tasks
from app.models import Document, DocumentStatus, User
from tests.helpers import PASSWORD, login
from tests.pipeline_helpers import FakeRouter, receipt, status_of, upload
from tests.test_connected_accounts import (  # noqa: F401 - the google fixture is used by name
    ACCESS,
    CLIENT_SECRET,
    REFRESH,
    FakeGoogle,
    connect,
    google,
)
from tests.test_mail_import import FakeRender, ImportGmail, page_rows, process
from tests.test_mail_review import (  # noqa: F401 - fixtures used by name
    SECRET_BODY,
    account,
    asha,
    asha_client,
    clock,
    gmail,
    search,
)
from tests.test_passwords import OTHER, SECRET, add_account, statement

AUTH_CODE = "4/auth-code"  # what connect() sends back from Google

# 13 to 19 digits, maybe in groups split by spaces or dashes, standing alone (not the decimals of
# a duration or part of an id); a card number if it passes Luhn.
DIGIT_RUN = re.compile(r"(?<![\w.-])\d(?:[ -]?\d){12,18}(?![\w-]|\.\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def card_numbers(text: str) -> list[str]:
    found = []
    for match in DIGIT_RUN.finditer(text):
        digits = re.sub(r"\D", "", match.group())
        if luhn(digits):
            found.append(match.group())
    return found


def test_the_detectors_find_what_they_look_for() -> None:
    assert card_numbers("paid with 4111 1111 1111 1111 today") == ["4111 1111 1111 1111"]
    assert card_numbers("card 5555-5555-5555-4444") == ["5555-5555-5555-4444"]
    assert card_numbers("card ending 4242, doc 1234567890123") == []  # not Luhn
    assert card_numbers("at 2026-12-24 10:54:01") == []
    assert card_numbers("succeeded in 0.08826824999414384s") == []
    assert card_numbers("card 4111111111111111.") == ["4111111111111111"]
    assert EMAIL.findall("sent to Asha.Gmail@gmail.com.") == ["Asha.Gmail@gmail.com"]


def test_no_secret_or_personal_detail_is_logged(
    gmail: object,
    google: FakeGoogle,
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.DEBUG)
    sent_to_ai: list[str] = []
    answer = FakeRouter.complete_structured

    def recording(self: FakeRouter, system: str, messages: Any, *args: Any, **kw: Any) -> Any:
        sent_to_ai.append(system + "\n" + "\n".join(repr(m) for m in messages))
        return answer(self, system, messages, *args, **kw)

    monkeypatch.setattr(FakeRouter, "complete_structured", recording)
    secrets = [PASSWORD, SECRET, OTHER, REFRESH, ACCESS, CLIENT_SECRET, AUTH_CODE, SECRET_BODY]

    # Signing in: a wrong password, then the right one (asha_client signed in already).
    with TestClient(asha_client.app) as other:
        assert login(other, asha.email, "Wr0ng-guess-pw").status_code == 401
        assert login(other, asha.email).status_code == 200
        secrets += ["Wr0ng-guess-pw", other.cookies["i360_session"]]

    # A receipt through the whole pipeline.
    bill = upload(asha_client, receipt())
    assert status_of(asha.id, bill) == DocumentStatus.PROCESSED

    # A locked statement: a wrong password, then the right one, saved.
    account_id = add_account(asha_client)
    locked = upload(asha_client, statement(), "ENBD_Statement_Nov.pdf")
    assert status_of(asha.id, locked) == DocumentStatus.PASSWORD_NEEDED
    asha_client.post(f"/documents/{locked}/password", json={"password": OTHER})
    response = asha_client.post(
        f"/documents/{locked}/password",
        json={"password": SECRET, "save": True, "account_id": account_id},
    )
    assert response.status_code == 200, response.text

    # An upload token, made and used by the Shortcut.
    token = asha_client.post("/upload-tokens", json={"label": "iPhone"}).json()["token"]
    secrets.append(token)
    with TestClient(asha_client.app) as shortcut:
        response = shortcut.post(
            "/upload-token/documents",
            files=[("files", ("bill.jpg", receipt(), "image/jpeg"))],
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 201, response.text

    # A Gmail search, its emails processed into documents by the pipeline. As test_mail_import's
    # `importer`, but the pipeline runs.
    monkeypatch.setattr(tasks, "make_http", lambda: ImportGmail())
    monkeypatch.setattr(tasks, "IMPORT_PROCESSED", True)
    monkeypatch.setattr(importing, "render_email", FakeRender())
    session = search(asha_client, account)
    process(asha_client, session["id"], [r.id for r in page_rows(asha.id, session["id"])])
    with user_session(asha.id) as db:
        assert db.query(Document).count() >= 6, "expected the emails to become documents"

    # A Google account connected through the sign-in screen (last: it replaces the token the
    # Gmail fake expects).
    connect(asha_client)

    out, err = capfd.readouterr()
    logged = "\n".join([*(r.getMessage() for r in caplog.records), caplog.text, out, err])
    assert len(caplog.records) > 20, "expected the flows to log something"
    leaked = [s for s in secrets if s in logged]
    assert not leaked, f"secrets in the logs: {len(leaked)} of {len(secrets)}"
    assert card_numbers(logged) == []
    assert EMAIL.findall(logged) == []

    assert len(sent_to_ai) >= 3, "expected triage, extraction and the quick read"
    prompts = "\n".join(sent_to_ai)
    passwords_and_tokens = [s for s in secrets if s != SECRET_BODY]  # the email body is input
    assert not [s for s in passwords_and_tokens if s in prompts], "a secret was sent to the AI"

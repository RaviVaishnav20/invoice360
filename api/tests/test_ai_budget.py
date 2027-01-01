# ruff: noqa: F811 - the fixtures imported from test_mail_review and test_mail_sync are parameters
"""AI cost view and per-user budget (S-33.2, architecture §13, §14).

- the admin's AI cost page: by user, stage, provider and month, the average per document, and
  that every figure is the sum of `llm_calls`; read through `admin_spending_ai_costs` only
- setting a budget: validation, audit, and that only an admin may
- the pause: bulk and Gmail documents wait before an AI stage once the budget is reached, single
  uploads carry on, the user and the admins are told once a month, and Gmail sync waits
- the resume: a raised budget or a new month lets paused documents go on

The AI is never called: triage answers from a recorded fixture and logs a made-up cost.
"""

import datetime as dt
import uuid
from collections.abc import Iterator, Sequence
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text, update
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.budget import service as budget
from app.config import APP_ADMIN_ROLE, APP_USER_ROLE, ModelPrice, get_settings
from app.db import get_engine, user_session
from app.google import importing
from app.google import tasks as google_tasks
from app.llm.base import ChatMessage, ImageInput, JsonSchema, Usage
from app.llm.router import CallContext
from app.models import (
    AuditLog,
    Document,
    DocumentStatus,
    LLMCall,
    Notification,
    User,
    UserRole,
)
from tests.helpers import admin_can_read, make_user, signed_in
from tests.pipeline_helpers import (
    FakeRouter,
    jpeg,
    make_document,
    path_of,
    skip_quality_gate,
    triage_fixture,
)
from tests.test_mail_import import FakeRender, ImportGmail, page_rows
from tests.test_mail_review import (  # noqa: F401 - fixtures used by name
    FakeGmail,
    account,
    asha,
    asha_client,
    clock,
    gmail,
    search,
)
from tests.test_mail_sync import (  # noqa: F401 - fixtures used by name
    SyncGmail,
    connect_synced,
    mailbox,
    run,
)

NOW = dt.datetime(2026, 12, 24, 8, 0, tzinfo=dt.UTC)
TRIAGE_COST = Decimal("0.600000")
MODEL = "gpt-6.1-terra"
UNPRICED_MODELS = budget.unpriced_models  # the real check; `priced` replaces it
S = DocumentStatus
# Where a document read in full ends. Every upload reads as the same fake invoice, so neighbours
# in a batch are merged (S-17.3).
FINISHED = {S.PROCESSED, S.NEEDS_REVIEW, S.MERGED}


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """The budget month is December 2026; calls logged now count in the month of the real clock,
    so tests that log calls without a time pin them to `NOW` (`log_call`)."""
    monkeypatch.setattr(budget, "now", lambda: NOW)


@pytest.fixture(autouse=True)
def priced(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every configured model has a price (S-36.7), whatever the local `.env` says; only the
    budget check reads this, the calls' costs come from the fakes."""
    monkeypatch.setattr(budget, "unpriced_models", lambda: [])


@pytest.fixture
def root(db: Session) -> User:
    return make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)


@pytest.fixture
def root_client(root: User) -> Iterator[TestClient]:
    with signed_in(root.email) as client:
        yield client


def log_call(
    user_id: uuid.UUID | None,
    cost: Decimal | None,
    *,
    stage: str = "triage",
    document_id: uuid.UUID | None = None,
    at: dt.datetime = NOW,
    provider: str = "gpt",
    model: str = MODEL,
    status: str = "ok",
    http_status: int | None = None,
    error_code: str | None = None,
    error: str | None = None,
) -> None:
    """One `llm_calls` row, written as the router writes it (scoped, or unscoped for system)."""
    from app.llm.router import call_log_session

    with call_log_session(user_id) as db:
        db.add(
            LLMCall(
                user_id=user_id,
                document_id=document_id,
                stage=stage,
                provider=provider,
                model=model,
                schema_name="test",
                status=status,
                http_status=http_status,
                error_code=error_code,
                error=error,
                latency_ms=10,
                input_tokens=1000,
                output_tokens=100,
                cost_aed=cost,
                cost_usd=None
                if cost is None
                else (cost / Decimal("3.6725")).quantize(Decimal("0.000001")),
                created_at=at,
            )
        )
        db.commit()


class CostlyRouter(FakeRouter):
    """Triage that answers from a fixture and logs `TRIAGE_COST` for the call, at `NOW`."""

    def complete_structured(
        self,
        system: str,
        messages: Sequence[ChatMessage],
        images: Sequence[ImageInput],
        schema: JsonSchema,
        schema_name: str,
        *,
        context: CallContext,
    ) -> tuple[dict[str, Any], Usage]:
        answer = super().complete_structured(
            system, messages, images, schema, schema_name, context=context
        )
        log_call(context.user_id, TRIAGE_COST, document_id=context.document_id)
        return answer


@pytest.fixture
def costly_triage(monkeypatch: pytest.MonkeyPatch) -> CostlyRouter:
    from app.pipeline import triage

    router = CostlyRouter(triage_fixture("amazon_invoice"))
    monkeypatch.setattr(triage, "get_provider", lambda stage: router)
    skip_quality_gate(monkeypatch)
    return router


def set_budget(db: Session, user: User, aed: str | None) -> None:
    db.execute(
        update(User)
        .where(User.id == user.id)
        .values(ai_budget_aed=None if aed is None else Decimal(aed))
    )
    db.commit()


def docs_of(user_id: uuid.UUID) -> list[Document]:
    with user_session(user_id) as db:
        rows = list(db.scalars(select(Document).order_by(Document.seq)))
        for row in rows:
            db.expunge(row)
        return rows


def budget_notices(user_id: uuid.UUID) -> list[Notification]:
    with user_session(user_id) as db:
        rows = list(
            db.scalars(select(Notification).where(Notification.type == budget.NOTIFICATION_TYPE))
        )
        for row in rows:
            db.expunge(row)
        return rows


def upload_files(client: TestClient, count: int) -> list[uuid.UUID]:
    files = [("files", (f"bill-{n}.jpg", jpeg(), "image/jpeg")) for n in range(count)]
    response = client.post("/documents", files=files)
    assert response.status_code == 201, response.text
    return [uuid.UUID(r["document_id"]) for r in response.json()["results"]]


# --- The admin's AI cost page ---


def owner_sum(engine: Engine, start: dt.datetime, end: dt.datetime) -> tuple[Decimal, int]:
    """The month's cost and calls straight from `llm_calls`, as the table's owner."""
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT coalesce(sum(cost_aed), 0), count(*) FROM llm_calls "
                "WHERE created_at >= :start AND created_at < :end"
            ),
            {"start": start, "end": end},
        ).one()
    return Decimal(row[0]), row[1]


def test_costs_match_the_sum_of_llm_calls(
    db: Session, owner_engine: Engine, root_client: TestClient
) -> None:
    asha = make_user(db, email="asha@example.com", name="Asha")
    ben = make_user(db, email="ben@example.com", name="Ben")
    set_budget(db, asha, "4.00")
    d1 = make_document(asha.id).id
    d2 = make_document(asha.id).id
    d3 = make_document(ben.id).id
    log_call(asha.id, Decimal("0.5"), stage="triage", document_id=d1)
    log_call(asha.id, Decimal("1.5"), stage="extract", document_id=d1)
    log_call(
        asha.id,
        Decimal("2.0"),
        stage="extract",
        document_id=d2,
        provider="claude",
        model="claude-opus-5-5",
    )
    log_call(asha.id, Decimal("0.25"), stage="email_label")  # no document
    # 21:00 UTC on 30 November is 01:00 on 1 December in the UAE: December's.
    december_1 = dt.datetime(2026, 11, 30, 21, 0, tzinfo=dt.UTC)
    log_call(asha.id, Decimal("0.75"), stage="triage", document_id=d2, at=december_1)
    # 19:00 UTC on 30 November is still November in the UAE.
    log_call(asha.id, Decimal("1.0"), at=dt.datetime(2026, 11, 30, 19, 0, tzinfo=dt.UTC))
    log_call(ben.id, Decimal("3.0"), stage="extract", document_id=d3)
    log_call(ben.id, None, stage="extract", status="error")  # failed: no usage, no cost
    log_call(None, Decimal("4.0"), stage="generate_type")  # a system call

    response = root_client.get("/admin/ai-costs", params={"month": "2026-12"})
    assert response.status_code == 200, response.text
    body = response.json()

    start, end = budget.month_bounds(dt.date(2026, 12, 1))
    total, calls = owner_sum(owner_engine, start, end)
    assert Decimal(body["cost_aed"]) == total == Decimal("12.0")
    assert body["calls"] == calls == 8
    assert (body["failed_calls"], body["unpriced_calls"], body["documents"]) == (1, 1, 3)
    # The calls made for a document (7.75 AED) over the 3 documents that had calls.
    assert Decimal(body["avg_per_document_aed"]) == Decimal("2.583333")
    assert Decimal(body["cost_usd"]) > 0

    users = {u["display_name"]: u for u in body["users"]}
    assert set(users) == {"Root", "Asha", "Ben", "System"}
    assert Decimal(users["Asha"]["cost_aed"]) == Decimal("5.0")
    assert (users["Asha"]["calls"], users["Asha"]["documents"]) == (5, 2)
    assert Decimal(users["Asha"]["avg_per_document_aed"]) == Decimal("2.375")
    assert Decimal(users["Asha"]["budget_aed"]) == Decimal("4.00")
    assert users["Asha"]["budget_reached"] is True
    assert Decimal(users["Ben"]["cost_aed"]) == Decimal("3.0")
    assert users["Ben"]["budget_reached"] is False
    assert (users["Root"]["calls"], users["Root"]["avg_per_document_aed"]) == (0, None)
    assert users["System"]["user_id"] is None and Decimal(users["System"]["cost_aed"]) == 4
    assert sum(Decimal(u["cost_aed"]) for u in body["users"]) == total

    stages = {s["stage"]: Decimal(s["cost_aed"]) for s in body["stages"]}
    assert stages == {
        "extract": Decimal("6.5"),
        "generate_type": Decimal("4.0"),
        "triage": Decimal("1.25"),
        "email_label": Decimal("0.25"),
    }
    most_expensive_first = ["extract", "generate_type", "triage", "email_label"]
    assert [s["stage"] for s in body["stages"]] == most_expensive_first
    providers = {(p["provider"], p["model"]): Decimal(p["cost_aed"]) for p in body["providers"]}
    assert providers == {("gpt", MODEL): Decimal("10.0"), ("claude", "claude-opus-5-5"): 2}

    months = body["months"]
    assert len(months) == 12
    assert (months[0]["month"], months[-1]["month"]) == ("2026-01-01", "2026-12-01")
    assert (Decimal(months[-2]["cost_aed"]), months[-2]["calls"]) == (Decimal("1.0"), 1)
    assert (Decimal(months[-1]["cost_aed"]), months[-1]["calls"]) == (total, calls)

    # Another month: November's one call; a past month never shows a budget as reached.
    november = root_client.get("/admin/ai-costs", params={"month": "2026-11"}).json()
    assert (Decimal(november["cost_aed"]), november["calls"]) == (Decimal("1.0"), 1)
    assert all(u["budget_reached"] is False for u in november["users"])
    # This month by default.
    assert root_client.get("/admin/ai-costs").json()["month"] == "2026-12-01"


@pytest.mark.parametrize("month", ["2026-13", "2026-1", "december", "2026-12-01"])
def test_a_bad_month_is_refused(root_client: TestClient, month: str) -> None:
    assert root_client.get("/admin/ai-costs", params={"month": month}).status_code == 422


def test_the_cost_view_is_read_as_app_admin_only(clean_state: None, owner_engine: Engine) -> None:
    assert admin_can_read(owner_engine, "admin_spending_ai_costs")
    # app_user (every request) may not read it, scoped or not.
    with get_engine().connect() as conn, pytest.raises(ProgrammingError, match="permission"):
        conn.execute(text("SELECT 1 FROM admin_spending_ai_costs"))
    with owner_engine.connect() as conn:
        columns = conn.scalars(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'admin_spending_ai_costs' ORDER BY ordinal_position"
            )
        ).all()
        grants = conn.scalars(
            text(
                "SELECT grantee FROM information_schema.role_table_grants "
                "WHERE table_name = 'admin_spending_ai_costs'"
            )
        ).all()
    # Names, counts, costs and the provider's error code only: never a prompt, an output or an
    # error message (S-34.23).
    assert columns == [
        "id",
        "user_id",
        "document_id",
        "created_at",
        "stage",
        "provider",
        "model",
        "status",
        "is_fallback",
        "input_tokens",
        "output_tokens",
        "cost_usd",
        "cost_aed",
        "http_status",
        "error_code",
    ]
    assert APP_ADMIN_ROLE in grants and APP_USER_ROLE not in grants


def test_failed_calls_show_their_code_never_their_message(
    db: Session, root_client: TestClient
) -> None:
    asha = make_user(db, email="asha@example.com", name="Asha")
    message = "Invalid prompt: flagged (filtered: self_harm)"
    for _ in range(2):
        log_call(
            asha.id,
            None,
            stage="statement_extract",
            status="refused",
            http_status=400,
            error_code="invalid_prompt",
            error=f"GPT returned HTTP 400: invalid_prompt: {message}",
        )
    log_call(asha.id, None, stage="extract", status="error", http_status=503)
    log_call(asha.id, Decimal("1.0"), stage="extract")  # ok: not a failure

    response = root_client.get("/admin/ai-costs", params={"month": "2026-12"})
    assert response.status_code == 200, response.text
    failures = response.json()["failures"]

    assert [
        (f["stage"], f["status"], f["http_status"], f["error_code"], f["calls"]) for f in failures
    ] == [
        ("statement_extract", "refused", 400, "invalid_prompt", 2),
        ("extract", "error", 503, None, 1),
    ]
    assert message not in response.text and "self_harm" not in response.text


# --- Setting a budget ---


def test_an_admin_sets_changes_and_removes_a_budget(
    db: Session, root: User, root_client: TestClient
) -> None:
    asha = make_user(db, email="asha@example.com", name="Asha")
    db.execute(
        update(User).where(User.id == asha.id).values(ai_budget_notified_month=dt.date(2026, 12, 1))
    )
    db.commit()

    response = root_client.put(f"/admin/users/{asha.id}/ai-budget", json={"budget_aed": "25.50"})
    assert response.status_code == 200, response.text
    assert response.json() == {"user_id": str(asha.id), "budget_aed": "25.50"}
    db.expire_all()
    row = db.get(User, asha.id)
    assert row is not None
    assert row.ai_budget_aed == Decimal("25.50")
    assert row.ai_budget_notified_month is None  # a budget reached again is told again

    assert root_client.put(
        f"/admin/users/{asha.id}/ai-budget", json={"budget_aed": None}
    ).json() == {"user_id": str(asha.id), "budget_aed": None}
    db.expire_all()
    assert db.get(User, asha.id).ai_budget_aed is None  # type: ignore[union-attr]

    # The same value again isn't a change: no audit entry for it.
    root_client.put(f"/admin/users/{asha.id}/ai-budget", json={"budget_aed": None})
    entries = list(
        db.scalars(
            select(AuditLog).where(AuditLog.action == "user.ai_budget").order_by(AuditLog.at)
        )
    )
    assert [(e.actor_id, e.target_user_id, e.details) for e in entries] == [
        (root.id, asha.id, {"from": None, "to": "25.50"}),
        (root.id, asha.id, {"from": "25.50", "to": None}),
    ]


def test_a_budget_is_refused_while_a_model_has_no_price(
    db: Session, root_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S-36.7 (REVIEW M15): a call to a model without a price costs nothing, so a budget would
    never be reached. Removing a budget is still allowed."""
    monkeypatch.setattr(budget, "unpriced_models", UNPRICED_MODELS)
    asha = make_user(db, email="asha@example.com", name="Asha")
    settings = get_settings()
    configured = settings.configured_deployments()
    missing = sorted(configured)[0]
    prices = {d: ModelPrice(input=Decimal(1), output=Decimal(2)) for d in configured - {missing}}
    monkeypatch.setattr(settings, "llm_prices", prices)
    assert budget.unpriced_models() == [missing]

    response = root_client.put(f"/admin/users/{asha.id}/ai-budget", json={"budget_aed": "10"})
    assert response.status_code == 409
    assert response.json()["detail"] == (
        f"Add a price to LLM_PRICES for {missing} before setting a budget."
    )
    db.expire_all()
    assert db.get(User, asha.id).ai_budget_aed is None  # type: ignore[union-attr]
    removed = root_client.put(f"/admin/users/{asha.id}/ai-budget", json={"budget_aed": None})
    assert removed.status_code == 200

    prices[missing] = ModelPrice(input=Decimal(1), output=Decimal(2))
    assert budget.unpriced_models() == []
    response = root_client.put(f"/admin/users/{asha.id}/ai-budget", json={"budget_aed": "10"})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("value", ["0", "-5", "abc", "1.234", "12345678901.00"])
def test_a_bad_budget_is_refused(db: Session, root_client: TestClient, value: str) -> None:
    asha = make_user(db, email="asha@example.com", name="Asha")
    response = root_client.put(f"/admin/users/{asha.id}/ai-budget", json={"budget_aed": value})
    assert response.status_code == 422
    db.expire_all()
    assert db.get(User, asha.id).ai_budget_aed is None  # type: ignore[union-attr]


def test_an_unknown_user_is_404(root_client: TestClient) -> None:
    response = root_client.put(f"/admin/users/{uuid.uuid4()}/ai-budget", json={"budget_aed": "5"})
    assert response.status_code == 404


# --- The pause ---


def test_under_budget_a_bulk_upload_runs(
    db: Session, costly_triage: CostlyRouter, asha: User, asha_client: TestClient
) -> None:
    set_budget(db, asha, "10")
    ids = upload_files(asha_client, 2)
    assert {d.status for d in docs_of(asha.id)} <= FINISHED
    assert len(ids) == 2 and len(costly_triage.requests) == 2


def test_with_no_budget_nothing_ever_pauses(
    costly_triage: CostlyRouter, asha: User, asha_client: TestClient
) -> None:
    log_call(asha.id, Decimal("1000"))
    upload_files(asha_client, 2)
    assert S.PAUSED not in {d.status for d in docs_of(asha.id)}


def test_over_budget_a_single_upload_continues_and_a_bulk_one_pauses(
    db: Session, root: User, costly_triage: CostlyRouter, asha: User, asha_client: TestClient
) -> None:
    set_budget(db, asha, "1")
    log_call(asha.id, Decimal("1.0"))  # reached exactly

    [single] = upload_files(asha_client, 1)
    single_doc = next(d for d in docs_of(asha.id) if d.id == single)
    assert single_doc.status in FINISHED

    bulk = upload_files(asha_client, 3)
    paused = [d for d in docs_of(asha.id) if d.id in bulk]
    assert {(d.status, d.paused_stage) for d in paused} == {(S.PAUSED, "triage")}
    assert path_of(asha.id, bulk[0])[-1] == (S.QUALITY, S.PAUSED)
    assert len(costly_triage.requests) == 1  # only the single upload was triaged

    # The batch shows them as paused.
    batches = asha_client.get("/batches").json()["items"]
    assert batches[0]["counts"] == {"paused": 3}

    # Told once: the user, and every admin.
    [notice] = budget_notices(asha.id)
    assert (notice.title, notice.link) == (budget.USER_TITLE, budget.UPLOAD_LINK)
    [admin_notice] = budget_notices(root.id)
    assert admin_notice.title == "Asha reached their AI budget"
    assert admin_notice.body == "AED 1.00 this month. Their bulk and Gmail imports are paused."
    assert admin_notice.link == budget.ADMIN_LINK

    # Another bulk upload this month pauses too, and isn't told again.
    upload_files(asha_client, 2)
    assert len(budget_notices(asha.id)) == 1 and len(budget_notices(root.id)) == 1


def test_a_budget_pause_stops_a_gmail_import_mid_way(
    db: Session,
    gmail: FakeGmail,
    monkeypatch: pytest.MonkeyPatch,
    costly_triage: CostlyRouter,
    root: User,
    root_client: TestClient,
    asha: User,
    asha_client: TestClient,
    account: uuid.UUID,
) -> None:
    fake = ImportGmail()
    monkeypatch.setattr(google_tasks, "make_http", lambda: fake)
    monkeypatch.setattr(google_tasks, "IMPORT_PROCESSED", True)
    monkeypatch.setattr(importing, "render_email", FakeRender())
    # Each triage costs 0.60 AED: the first two documents spend 1.20 of a 1.00 budget.
    set_budget(db, asha, "1")

    session = search(asha_client, account)
    response = asha_client.post(
        f"/mail/sessions/{session['id']}/decisions",
        json={"action": "process", "ids": [str(r.id) for r in page_rows(asha.id, session["id"])]},
    )
    assert response.status_code == 200, response.text

    docs = docs_of(asha.id)
    assert len(docs) == 8 and {d.source_channel for d in docs} == {"gmail"}
    statuses = [(d.status, d.paused_stage) for d in docs]
    # The first document was read in full; the second was triaged, which reached the budget, so
    # it waits before extraction; the other six wait before triage.
    assert statuses[0][0] in FINISHED
    assert statuses[1] == (S.PAUSED, "extract")
    assert statuses[2:] == [(S.PAUSED, "triage")] * 6
    assert len(costly_triage.requests) == 2
    assert len(budget_notices(asha.id)) == 1 and len(budget_notices(root.id)) == 1

    # The admin's page shows the cost and the paused documents.
    page = root_client.get("/admin/ai-costs").json()
    me = next(u for u in page["users"] if u["display_name"] == "Asha")
    assert Decimal(me["cost_aed"]) == 2 * TRIAGE_COST
    assert me["budget_reached"] is True and me["paused_documents"] == 7

    # The admin raises the budget: they go on at once, each from the stage it waited before.
    response = root_client.put(f"/admin/users/{asha.id}/ai-budget", json={"budget_aed": "100"})
    assert response.status_code == 200
    after = docs_of(asha.id)
    assert {d.status for d in after} <= FINISHED
    assert all(d.paused_stage is None for d in after)
    assert len(costly_triage.requests) == 8  # the second document wasn't triaged twice
    second = path_of(asha.id, after[1].id)
    resumed = second.index((S.PAUSED, S.TRIAGE))
    assert second[resumed - 1 : resumed + 2] == [
        (S.TRIAGE, S.PAUSED),
        (S.PAUSED, S.TRIAGE),
        (S.TRIAGE, S.EXTRACTING),
    ]


def test_paused_documents_go_on_in_a_new_month(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    costly_triage: CostlyRouter,
    asha: User,
    asha_client: TestClient,
) -> None:
    set_budget(db, asha, "1")
    log_call(asha.id, Decimal("5"))
    bulk = upload_files(asha_client, 2)
    assert budget.resume_all() == 0  # still over budget: they stay
    assert {d.status for d in docs_of(asha.id)} == {S.PAUSED}

    # January: nothing spent yet.
    monkeypatch.setattr(budget, "now", lambda: dt.datetime(2027, 1, 1, 0, 30, tzinfo=dt.UTC))
    assert budget.resume_all() == 2
    assert {d.status for d in docs_of(asha.id) if d.id in bulk} <= FINISHED


def test_a_document_already_in_an_ai_stage_is_not_paused(asha: User, db: Session) -> None:
    set_budget(db, asha, "1")
    log_call(asha.id, Decimal("5"))
    document = make_document(asha.id, S.TRIAGE)
    with user_session(asha.id) as session:
        row = session.get(Document, document.id)
        assert row is not None
        row.source_channel = "gmail"
        # Waiting before extraction: paused. In triage itself (a message delivered again): not.
        assert budget.should_pause(session, row, "extract")
        assert not budget.should_pause(session, row, "triage")


def test_the_beat_checks_paused_documents_every_10_minutes() -> None:
    from app.worker import celery_app

    entry = celery_app.conf.beat_schedule["resume-paused"]
    assert entry["task"] == "budget.resume_paused"
    assert entry["options"] == {"queue": "maintenance"}


def test_the_month_follows_the_uae_calendar() -> None:
    assert budget.month_of(dt.datetime(2026, 11, 30, 20, 0, tzinfo=dt.UTC)) == dt.date(2026, 12, 1)
    assert budget.month_of(dt.datetime(2026, 11, 30, 19, 59, tzinfo=dt.UTC)) == dt.date(2026, 11, 1)
    start, end = budget.month_bounds(dt.date(2026, 12, 1))
    assert start == dt.datetime(2026, 11, 30, 20, 0, tzinfo=dt.UTC)
    assert end == dt.datetime(2026, 12, 31, 20, 0, tzinfo=dt.UTC)


# --- Gmail sync ---


def test_gmail_sync_waits_while_the_budget_is_reached(
    db: Session, mailbox: SyncGmail, root: User, asha: User
) -> None:
    account_id = connect_synced(asha.id)
    mailbox.add(3)
    set_budget(db, asha, "1")
    log_call(asha.id, Decimal("2"))

    result = run(asha.id, account_id)
    assert result.skipped == "budget"
    assert mailbox.history_calls == []  # Gmail wasn't read: no new emails, no quick read
    assert len(budget_notices(asha.id)) == 1

    set_budget(db, asha, "50")
    result = run(asha.id, account_id)
    assert result.skipped is None and result.saved == 1  # it reads from where it stopped

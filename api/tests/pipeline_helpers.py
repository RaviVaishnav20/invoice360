"""Helpers for pipeline, state machine and events tests."""

import io
import json
import os
import re
import threading
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import redis
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

from app.db import user_session
from app.documents.states import user_channel
from app.llm.base import ChatMessage, ImageInput, JsonSchema, Usage
from app.llm.router import CallContext
from app.models import Document, DocumentEvent, DocumentStatus
from app.redis_client import get_redis


def jpeg() -> bytes:
    """A real JPEG with random pixels, so each call is a different file. Large and sharp enough to
    pass the quality checks (S-6.1)."""
    out = io.BytesIO()
    Image.frombytes("L", (640, 640), os.urandom(640 * 640)).save(out, "JPEG")
    return out.getvalue()


def receipt(
    size: tuple[int, int] = (900, 1200),
    fmt: str = "JPEG",
    *,
    blur: float = 0,
    light: float = 1.0,
    exif: Image.Exif | None = None,
) -> bytes:
    """A made-up receipt photo: lines of dark text on off-white paper. `blur` is a Gaussian blur
    radius in pixels; `light` scales the brightness (0.15 is a dark room). Sharp, well-lit ones
    pass the quality checks."""
    width, height = size
    image = Image.new("RGB", size, (214, 210, 200))
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=max(10, width // 30))
    line = max(14, width // 22)
    for row, y in enumerate(range(line, height - line, line)):
        text = f"ITEM {row:03d}  QTY {row % 7 + 1}  AED {row * 13 % 997:>4}.{row * 7 % 100:02d}"
        draw.text((width // 15, y), text, fill=(25, 25, 30), font=font)
    if blur:
        image = image.filter(ImageFilter.GaussianBlur(blur))
    if light != 1.0:
        image = ImageEnhance.Brightness(image).enhance(light)
    out = io.BytesIO()
    extra = {"exif": exif.tobytes()} if exif is not None else {}
    image.save(out, fmt, **extra)
    return out.getvalue()


def upload(client: TestClient, data: bytes | None = None, name: str = "bill.jpg") -> uuid.UUID:
    """Upload one image; returns its document ID."""
    files = [("files", (name, data or jpeg(), "application/octet-stream"))]
    response = client.post("/documents", files=files)
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["results"][0]["document_id"])


def make_document(user_id: uuid.UUID, status: DocumentStatus = DocumentStatus.QUEUED) -> Document:
    """A document row in `status`, inserted as its user, with no events."""
    with user_session(user_id) as db:
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename="bill.jpg",
            mime="image/jpeg",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status=status,
        )
        db.add(document)
        db.commit()
        return document


def status_of(user_id: uuid.UUID, document_id: uuid.UUID) -> str | None:
    with user_session(user_id) as db:
        document = db.get(Document, document_id)
        return document.status if document is not None else None


def events_of(user_id: uuid.UUID, document_id: uuid.UUID) -> list[DocumentEvent]:
    with user_session(user_id) as db:
        return list(
            db.query(DocumentEvent)
            .filter(DocumentEvent.document_id == document_id)
            .order_by(DocumentEvent.at, DocumentEvent.id)
        )


def path_of(user_id: uuid.UUID, document_id: uuid.UUID) -> list[tuple[str | None, str]]:
    return [(e.from_status, e.to_status) for e in events_of(user_id, document_id)]


class Listener:
    """Subscribed to one user's channel on the test Redis; collects what is published."""

    def __init__(self, user_id: uuid.UUID) -> None:
        self.pubsub: redis.client.PubSub = get_redis().pubsub(ignore_subscribe_messages=True)
        self.pubsub.subscribe(user_channel(user_id))
        self.pubsub.get_message(timeout=1)  # the subscribe confirmation

    def messages(self, wait: float = 0.3) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        while (message := self.pubsub.get_message(timeout=wait)) is not None:
            out.append(json.loads(message["data"]))
        return out

    def close(self) -> None:
        self.pubsub.close()


FULL_PATH: list[tuple[str | None, str]] = [
    (None, "queued"),
    ("queued", "preprocessing"),
    ("preprocessing", "quality"),
    ("quality", "triage"),
    ("triage", "extracting"),
    ("extracting", "validating"),
    ("validating", "processed"),
]


def skip_quality_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let documents through the quality stage (S-6.1) whatever their pages look like: for tests
    of other stages whose fixtures are tiny or flat-colour images."""
    from app.pipeline import tasks

    monkeypatch.setitem(tasks.STAGE_WORK, "quality", lambda db, stage, document: None)


TRIAGE_FIXTURES = Path(__file__).parent / "fixtures" / "triage"


def triage_fixture(name: str) -> dict[str, Any]:
    """A recorded triage answer from `fixtures/triage/<name>.json`."""
    data: dict[str, Any] = json.loads((TRIAGE_FIXTURES / f"{name}.json").read_text("utf-8"))
    return data


Answer = dict[str, Any] | Exception


class FakeRouter:
    """Stands in for a stage's router: answers with a fixture, or raises, and records each
    request. Never calls an AI service. Given a list, it answers with each item in turn (the last
    one repeats)."""

    def __init__(self, answer: Answer | list[Answer]) -> None:
        self.answers = list(answer) if isinstance(answer, list) else [answer]
        self.requests: list[dict[str, Any]] = []
        self.overrides: list[str | None] = []  # the provider each run was asked for (S-8.3)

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
        self.requests.append(
            {
                "system": system,
                "messages": list(messages),
                "images": list(images),
                "schema": schema,
                "schema_name": schema_name,
                "context": context,
            }
        )
        answer = self.answers[min(len(self.requests), len(self.answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return json.loads(json.dumps(answer)), Usage("claude", "fake", 1000, 80, 5, 1)


def fake_triage(
    monkeypatch: pytest.MonkeyPatch, answer: str | Answer | list[Answer] = "amazon_invoice"
) -> FakeRouter:
    """Make the triage stage answer with a fixture name, a dict, an error, or a list of them in
    turn (one per document)."""
    from app.pipeline import triage

    router = FakeRouter(triage_fixture(answer) if isinstance(answer, str) else answer)
    monkeypatch.setattr(triage, "get_provider", lambda stage: router)
    return router


EXTRACT_FIXTURES = Path(__file__).parent / "fixtures" / "extract"


def extract_fixture(name: str) -> dict[str, Any]:
    """A recorded generic extraction answer from `fixtures/extract/<name>.json`."""
    data: dict[str, Any] = json.loads((EXTRACT_FIXTURES / f"{name}.json").read_text("utf-8"))
    return data


def fake_extract(
    monkeypatch: pytest.MonkeyPatch,
    answer: str | Answer | list[Answer] = "amazon_ae",
) -> FakeRouter:
    """Make the extract stage answer with a fixture name, a dict, an error, or a list of them in
    turn (for the repair path)."""
    from app.pipeline import extract
    from app.registry import shadow

    router = FakeRouter(extract_fixture(answer) if isinstance(answer, str) else answer)

    def get_provider(stage: Any, override: Any = None) -> FakeRouter:
        router.overrides.append(override)
        return router

    monkeypatch.setattr(extract, "get_provider", get_provider)
    monkeypatch.setattr(shadow, "get_provider", get_provider)  # the background test (S-11.3)
    return router


CONTRACT_FIXTURES = Path(__file__).parent / "fixtures" / "contracts"


def contract_fixture(name: str = "etisalat_ae") -> dict[str, Any]:
    """A recorded contract answer (S-21.4) from `fixtures/contracts/<name>.json`."""
    data: dict[str, Any] = json.loads((CONTRACT_FIXTURES / f"{name}.json").read_text("utf-8"))
    return data


def fake_contract(
    monkeypatch: pytest.MonkeyPatch, answer: str | Answer | list[Answer] = "etisalat_ae"
) -> FakeRouter:
    """Make the contract read (S-21.4) answer with a fixture name, a dict, an error, or a list
    of them in turn (for the repair path)."""
    from app.pipeline import contract

    router = FakeRouter(contract_fixture(answer) if isinstance(answer, str) else answer)

    def get_provider(stage: Any, override: Any = None) -> FakeRouter:
        router.overrides.append(override)
        return router

    monkeypatch.setattr(contract, "get_provider", get_provider)
    return router


TRAVEL_RECORD_FIXTURES = Path(__file__).parent / "fixtures" / "travel_record"


def travel_record_fixture(name: str = "emirates_boarding_pass") -> dict[str, Any]:
    """A recorded travel record answer (S-34.20) from `fixtures/travel_record/<name>.json`."""
    path = TRAVEL_RECORD_FIXTURES / f"{name}.json"
    data: dict[str, Any] = json.loads(path.read_text("utf-8"))
    return data


def fake_travel_record(
    monkeypatch: pytest.MonkeyPatch, answer: str | Answer | list[Answer] = "emirates_boarding_pass"
) -> FakeRouter:
    """Make the travel record read (S-34.20) answer with a fixture name, a dict, an error, or a
    list of them in turn (for the repair path)."""
    from app.pipeline import travel_record

    router = FakeRouter(travel_record_fixture(answer) if isinstance(answer, str) else answer)

    def get_provider(stage: Any, override: Any = None) -> FakeRouter:
        router.overrides.append(override)
        return router

    monkeypatch.setattr(travel_record, "get_provider", get_provider)
    return router


STATEMENT_FIXTURES = Path(__file__).parent / "fixtures" / "statements"


def statement_fixture(name: str = "enbd_card") -> dict[str, Any]:
    """A recorded statement identify answer (S-25.1) from `fixtures/statements/<name>.json`."""
    data: dict[str, Any] = json.loads((STATEMENT_FIXTURES / f"{name}.json").read_text("utf-8"))
    return data


def fake_identify(
    monkeypatch: pytest.MonkeyPatch, answer: str | Answer | list[Answer] = "enbd_card"
) -> FakeRouter:
    """Make the statement identify call (S-25.1) answer with a fixture name, a dict, an error, or
    a list of them in turn."""
    from app.statements import identify

    router = FakeRouter(statement_fixture(answer) if isinstance(answer, str) else answer)
    monkeypatch.setattr(identify, "get_provider", lambda stage: router)
    return router


PAGE_FIXTURES = STATEMENT_FIXTURES / "pages"
ONE_PAGE: list[Answer] = [
    {
        "bank": "Emirates NBD",
        "account_last4": "4821",
        "period_start": "2026-11-01",
        "period_end": "2026-11-30",
        "currency": "AED",
        "transactions": [
            {
                "date": "2026-11-03",
                "description": "CARREFOUR MOE",
                "debit": "120.50",
                "credit": None,
            }
        ],
    }
]


def statement_pages_fixture(name: str = "enbd_card_12") -> list[dict[str, Any]]:
    """Recorded page answers (S-25.2), one per page, from
    `fixtures/statements/pages/<name>.json`."""
    data: list[dict[str, Any]] = json.loads((PAGE_FIXTURES / f"{name}.json").read_text("utf-8"))
    return data


class PageRouter(FakeRouter):
    """Answers each statement page call with the answer for that page, whichever order the
    parallel calls come in. `pages[n]` is page n+1's answer; a list there gives that page's answers
    in turn (to test a repair)."""

    def __init__(self, pages: list[Answer | list[Answer]]) -> None:
        super().__init__([])
        self.pages = pages
        self.calls: dict[int, int] = {}
        self._lock = threading.Lock()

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
        found = re.search(r"page (\d+) of", str(messages[0]["content"]))
        assert found is not None, "not a statement page request"
        number = int(found.group(1))
        with self._lock:
            self.requests.append(
                {
                    "system": system,
                    "messages": list(messages),
                    "images": list(images),
                    "schema": schema,
                    "schema_name": schema_name,
                    "context": context,
                    "page": number,
                }
            )
            self.calls[number] = self.calls.get(number, 0) + 1
            answers = self.pages[number - 1]
            if isinstance(answers, list):
                answer = answers[min(self.calls[number], len(answers)) - 1]
            else:
                answer = answers
        if isinstance(answer, Exception):
            raise answer
        return json.loads(json.dumps(answer)), Usage("claude", "fake", 1000, 80, 5, 1)


def fake_statement_pages(
    monkeypatch: pytest.MonkeyPatch, pages: list[Answer | list[Answer]] | None = None
) -> PageRouter:
    """Make the statement page calls (S-25.2) answer per page; by default one page, one row."""
    from app.statements import extract

    router = PageRouter(list(pages) if pages is not None else list(ONE_PAGE))
    monkeypatch.setattr(extract, "get_provider", lambda stage, override=None: router)
    return router


GENERATOR_FIXTURES = Path(__file__).parent / "fixtures" / "generator"


def generator_fixture(name: str = "draft") -> dict[str, Any]:
    """A recorded type generator answer from `fixtures/generator/<name>.json`."""
    data: dict[str, Any] = json.loads((GENERATOR_FIXTURES / f"{name}.json").read_text("utf-8"))
    return data


def fake_generate(
    monkeypatch: pytest.MonkeyPatch, answer: str | Answer | list[Answer] = "draft"
) -> FakeRouter:
    """Make the type generator (S-11.2) answer with a fixture name, a dict or an error."""
    from app.registry import generator

    router = FakeRouter(generator_fixture(answer) if isinstance(answer, str) else answer)
    monkeypatch.setattr(generator, "get_provider", lambda stage: router)
    return router


def fake_item_category(
    monkeypatch: pytest.MonkeyPatch, answer: Answer | list[Answer] | None = None
) -> FakeRouter:
    """Make the item_category call (S-13.2) answer with a dict or an error. By default it puts
    nothing in a category."""
    from app.categorise import service

    router = FakeRouter({"items": []} if answer is None else answer)
    monkeypatch.setattr(service, "get_provider", lambda stage: router)
    return router


def fake_product_match(
    monkeypatch: pytest.MonkeyPatch, answer: Answer | list[Answer] | None = None
) -> FakeRouter:
    """Make the product_match call (S-19.1) answer with a dict or an error. By default it matches
    nothing (names it was asked about stay without a product)."""
    from app.products import service

    router = FakeRouter({"items": []} if answer is None else answer)
    monkeypatch.setattr(service, "get_provider", lambda stage: router)
    return router


def fake_merchant(
    monkeypatch: pytest.MonkeyPatch, answer: Answer | list[Answer] | None = None
) -> FakeRouter:
    """Make the merchant call (S-26.1) answer with a dict or an error. By default it names
    nothing (texts it was asked about keep their tidied text)."""
    from app.statements import merchants

    router = FakeRouter({"items": []} if answer is None else answer)
    monkeypatch.setattr(merchants, "get_provider", lambda stage: router)
    return router


def fake_txn_type(
    monkeypatch: pytest.MonkeyPatch, answer: Answer | list[Answer] | None = None
) -> FakeRouter:
    """Make the txn_type call (S-26.2) answer with a dict or an error. By default it answers
    nothing (rows the rules don't know stay untyped)."""
    from app.statements import classify

    router = FakeRouter({"items": []} if answer is None else answer)
    monkeypatch.setattr(classify, "get_provider", lambda stage: router)
    return router


def fake_email_label(
    monkeypatch: pytest.MonkeyPatch, answer: Answer | list[Answer] | None = None
) -> FakeRouter:
    """Make the Gmail quick read (email_label, S-31.2) answer with a dict or an error. By default
    it answers nothing (the page is labelled with no labels, and nothing is ticked)."""
    from app.google import label

    router = FakeRouter({"items": []} if answer is None else answer)
    monkeypatch.setattr(label, "get_provider", lambda stage: router)
    return router


COLUMNS_FIXTURES = STATEMENT_FIXTURES / "columns"


def columns_fixture(name: str = "enbd_savings") -> dict[str, Any]:
    """A recorded statement columns answer (S-25.4) from `fixtures/statements/columns/`."""
    data: dict[str, Any] = json.loads((COLUMNS_FIXTURES / f"{name}.json").read_text("utf-8"))
    return data


def fake_columns(
    monkeypatch: pytest.MonkeyPatch, answer: str | Answer | list[Answer] = "enbd_savings"
) -> FakeRouter:
    """Make the spreadsheet column mapping call (S-25.4) answer with a fixture name, a dict, an
    error, or a list of them in turn."""
    from app.statements import columns

    router = FakeRouter(columns_fixture(answer) if isinstance(answer, str) else answer)
    monkeypatch.setattr(columns, "get_provider", lambda stage: router)
    return router


def enbd_csv(
    rows: Sequence[tuple[str, str, str, str, str]] | None = None,
    *,
    opening: str = "5,000.00",
    account: str = "1012345678901",
) -> bytes:
    """A made-up Emirates NBD savings export: a few lines about the account, a blank line, the
    header, an opening balance row, then (date, description, debit, credit, balance) rows."""
    rows = rows or [
        ("03/11/2026", "CARREFOUR MOE", "120.50", "", "4,879.50"),
        ("05/11/2026", "SALARY NOV", "", "10,000.00", "14,879.50"),
        ("09/11/2026", "DEWA BILL 2026", "350.00", "", "14,529.50"),
    ]
    lines = [
        "Emirates NBD,,",
        f"Account Number:,{account},",
        "Statement period,01/11/2026 to 30/11/2026,",
        "",
        "Date,Value Date,Description,Debit,Credit,Balance",
        f'01/11/2026,01/11/2026,OPENING BALANCE,,,"{opening}"',
    ]
    for date, description, debit, credit, balance in rows:
        cells = [date, date, description, debit, credit, balance]
        lines.append(",".join(f'"{c}"' if "," in c else c for c in cells))
    lines += ["", "Total,,,470.50,10000.00,"]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")

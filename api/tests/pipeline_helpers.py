"""Helpers for pipeline, state machine and events tests."""

import io
import json
import os
import uuid
from typing import Any

import redis
from fastapi.testclient import TestClient
from PIL import Image

from app.db import user_session
from app.documents.states import user_channel
from app.models import Document, DocumentEvent, DocumentStatus
from app.redis_client import get_redis


def jpeg() -> bytes:
    """A real, small JPEG with random pixels, so each call is a different file."""
    out = io.BytesIO()
    Image.frombytes("L", (16, 16), os.urandom(256)).save(out, "JPEG")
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

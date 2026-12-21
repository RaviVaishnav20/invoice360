"""Test on sample: one of the admin's own invoices read with any version of a type (S-10.3, §12).

The admin picks a version and one of their own invoices. `start_test` stores a pending result in
Redis and queues `run_test` on the `llm` queue (an extraction can take a minute, too long for a
request). The task reads the document with that version, exactly as the extract stage would
(`app.pipeline.extract.plan_for` and `read_with_plan`), and stores the answer next to the
document's current extraction, so the admin can compare them.

Nothing is saved: the document, its invoice and `documents.extraction` stay as they were. To show
whether the answer would pass the validators, it is saved as the invoice inside a transaction that
is then rolled back. The model call is logged in `llm_calls` like any other, under the admin and the
document, with the version's `prompt_version`.

Results live in Redis for `RESULT_TTL_SECONDS` under `type_test:<id>`, with the owner's id: only
that admin can read them. They hold document content (the answer), so they are never logged, and
a failure records the error's class name only.
"""

import json
import logging
import uuid
from typing import Any, Literal

from sqlalchemy import select

from app.config import Stage, get_settings
from app.db import user_session
from app.llm.router import CallContext, get_provider
from app.models import Document, Invoice, InvoiceType, InvoiceTypeVersion
from app.pipeline.extract import build_request, load_prompt, plan_for, read_with_plan
from app.pipeline.pages import load_pages
from app.pipeline.save import save_invoice
from app.pipeline.validate import revalidate
from app.redis_client import get_redis
from app.registry.resolve import resolution_of
from app.storage import get_storage
from app.worker import celery_app

log = logging.getLogger(__name__)

RESULT_TTL_SECONDS = 3600
QUEUE = "llm"

Status = Literal["pending", "done", "failed"]


def _key(test_id: uuid.UUID | str) -> str:
    return f"type_test:{test_id}"


def _store(test_id: uuid.UUID | str, result: dict[str, Any]) -> None:
    get_redis().set(_key(test_id), json.dumps(result, default=str), ex=RESULT_TTL_SECONDS)


def read_result(test_id: uuid.UUID, owner_id: uuid.UUID) -> dict[str, Any] | None:
    """The result of a test, or None if there is none, it expired, or it isn't the owner's."""
    raw = get_redis().get(_key(test_id))
    if raw is None:
        return None
    result: dict[str, Any] = json.loads(raw)
    if result.get("owner_id") != str(owner_id):
        return None
    return result


def start_test(owner_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID) -> uuid.UUID:
    """Queue a test run and return its id. The caller has checked the document is the owner's
    invoice and the version exists."""
    test_id = uuid.uuid4()
    _store(test_id, {"owner_id": str(owner_id), "status": "pending"})
    run_test.apply_async(
        args=(str(test_id), str(owner_id), str(document_id), str(version_id)), queue=QUEUE
    )
    return test_id


@celery_app.task(name="registry.test_on_sample")
def run_test(test_id: str, owner_id: str, document_id: str, version_id: str) -> None:
    base = {"owner_id": owner_id}
    try:
        result = _run(uuid.UUID(owner_id), uuid.UUID(document_id), uuid.UUID(version_id))
    except Exception as exc:  # noqa: BLE001 - recorded for the admin by class name only
        log.warning("test on sample %s failed (%s)", test_id, type(exc).__name__)
        _store(test_id, {**base, "status": "failed", "error": type(exc).__name__})
        return
    _store(test_id, {**base, "status": "done", **result})
    log.info("test on sample %s done", test_id)


def _run(owner_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID) -> dict[str, Any]:
    schemas_path = get_settings().schemas_path
    prompt = load_prompt(schemas_path)
    with user_session(owner_id) as db:
        document = db.get(Document, document_id)  # row-level security: only the owner's
        version = db.get(InvoiceTypeVersion, version_id)
        if document is None or version is None:
            raise LookupError("document or version not found")
        type_ = db.get_one(InvoiceType, version.type_id)  # the foreign key guarantees it
        triage = dict(document.triage or {})
        plan = plan_for(schemas_path, prompt, triage, resolution_of(type_, version))
        messages, images = build_request(prompt, load_pages(db, document), get_storage())
        current = (document.extraction or {}).get("data")
        current_prompt_version = (document.extraction or {}).get("prompt_version")
        type_key, number = type_.key, version.version  # the rollback below expires both rows
        db.commit()  # nothing was written: end the read transaction before the model call

        router = get_provider(Stage.EXTRACT)
        context = CallContext(
            user_id=owner_id, document_id=document_id, prompt_version=plan.prompt_version
        )
        data, repaired = read_with_plan(router, prompt, plan, messages, images, context)

        # Validate as the pipeline would, then undo every write.
        try:
            document.extraction = {**(document.extraction or {}), "data": data}
            db.flush()
            save_invoice(db, document)
            invoice = db.scalars(select(Invoice).where(Invoice.document_id == document.id)).one()
            validation = revalidate(db, document, invoice)
        finally:
            db.rollback()

    return {
        "type_key": type_key,
        "version": number,
        "prompt_version": plan.prompt_version,
        "repaired": repaired,
        "output": data,
        "validation": validation,
        "current": current,
        "current_prompt_version": current_prompt_version,
    }

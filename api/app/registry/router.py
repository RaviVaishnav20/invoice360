"""The admin's Invoice types tab (S-10.3, architecture §5.2, §12).

    GET    /admin/types                               every type, with usage
    GET    /admin/types/samples                       the admin's own invoices, to test on
    GET    /admin/types/{key}                         a type, its versions and aliases
    GET    /admin/types/{key}/diff?from=&to=          what changed between two versions
    POST   /admin/types/{key}/versions                save an edit as a new version
    POST   /admin/types/{key}/versions/{n}/activate   test a version, then make it the active one
    POST   /admin/types/{key}/versions/{n}/override   make a refused version active, with a reason
    POST   /admin/types/{key}/rollback                go back to the previous version (or generic)
    POST   /admin/types/{key}/versions/{n}/test       test a version on one of your invoices
    POST   /admin/types/{key}/aliases                 add an alias
    DELETE /admin/types/{key}/aliases/{alias_id}      remove an alias
    GET    /admin/type-tests/{test_id}                a test's result

Every endpoint needs an admin (403 for a user, 401 signed out). Reads use the request's session
(the registry is readable by every session). Changes go through an unscoped session, the only kind
the registry accepts writes from, with the audit entry in the same transaction
(`app.registry.admin`).

Activating runs the regression gate first (S-33.1, `app.registry.gate`): the endpoint answers 202
with the gate, `testing` until the worker finishes it; the type's page shows each version's newest
gate.

Usage counts across users come from `admin_type_usage()`, which returns counts only (§13). Samples
are listed through the request's session, so an admin only ever tests on their own invoices.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Path, Query, status
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.audit import record
from app.auth.deps import AdminUser, UserDB
from app.models import (
    AuditAction,
    Invoice,
    InvoiceType,
    InvoiceTypeAlias,
    InvoiceTypeVersion,
    Merchant,
    TypeFamily,
    TypeVersionGate,
)
from app.models.type_registry import TYPE_KEY_PATTERN
from app.registry import admin as registry
from app.registry import gate as gates
from app.registry.testing import read_result, start_test

router = APIRouter(prefix="/admin", tags=["invoice types"], responses={401: {}, 403: {}})

Key = Annotated[str, Path(pattern=TYPE_KEY_PATTERN, max_length=200)]
Number = Annotated[int, Path(ge=1)]

TEST_NOT_FOUND = "No test with this ID, or it has expired."
SAMPLE_NOT_FOUND = "Pick one of your own invoices."
NOT_AN_INVOICE_TYPE = "Only invoice types can be tested on an invoice."
SAMPLE_LIMIT = 200


class TypeRow(BaseModel):
    key: str
    display_name: str
    family: str
    origin: str
    status: str
    active_version: int | None
    documents_processed: int
    recent_documents: int  # in the last 30 days
    needs_review_pct: float | None  # of the last 30 days' documents; None when there were none
    last_used_at: datetime | None


class GateOut(BaseModel):
    """A regression gate run (S-33.1): ratios, counts and field names only."""

    id: uuid.UUID
    status: str
    baseline_version: int | None
    tolerance: Decimal
    scores: dict[str, Any] | None
    error: str | None
    override_reason: str | None
    created_at: datetime
    finished_at: datetime | None
    overridden_at: datetime | None


class VersionOut(BaseModel):
    id: uuid.UUID
    version: int
    prompt: str
    schema_ext: dict[str, Any] | None
    source: str | None
    model_pref: str | None
    eval_scores: dict[str, Any] | None
    shadow_results: dict[str, Any] | None
    activation: str | None
    is_active: bool
    activated_at: datetime | None
    rolled_back_at: datetime | None
    rollback_reason: dict[str, Any] | None
    created_at: datetime
    gate: GateOut | None = None  # the newest regression gate run, if any


class AliasOut(BaseModel):
    id: uuid.UUID
    alias: str


class TypeDetail(TypeRow):
    merchant_or_bank: str
    country: str
    category: str | None
    doc_kind: str | None
    versions: list[VersionOut]
    aliases: list[AliasOut]


class DiffOut(BaseModel):
    from_version: int
    to_version: int
    prompt: list[str]
    schema_: list[str] = Field(serialization_alias="schema")


class NewVersionRequest(BaseModel):
    base_version: int = Field(ge=1)
    prompt: str = Field(max_length=registry.MAX_PROMPT_LENGTH + 1000)
    schema_ext: dict[str, Any] | None = None


class SwitchOut(BaseModel):
    previous_version: int | None
    active_version: int | None  # None: rolled back to the generic extractor (S-11.4)


class OverrideRequest(BaseModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


class AliasRequest(BaseModel):
    alias: str = Field(min_length=1, max_length=255)


class SampleOut(BaseModel):
    document_id: uuid.UUID
    invoice_id: uuid.UUID
    merchant: str | None
    date: date | None
    currency: str | None
    grand_total: Decimal | None
    type_key: str | None
    type_version: int | None


class TestRequest(BaseModel):
    document_id: uuid.UUID


class TestStarted(BaseModel):
    test_id: uuid.UUID


class TestResult(BaseModel):
    status: Literal["pending", "done", "failed"]
    type_key: str | None = None
    version: int | None = None
    prompt_version: str | None = None
    repaired: bool | None = None
    output: dict[str, Any] | None = None
    validation: dict[str, Any] | None = None
    current: dict[str, Any] | None = None
    current_prompt_version: str | None = None
    error: str | None = None


def _fail(exc: registry.RegistryError) -> HTTPException:
    code = {
        registry.NotFound: status.HTTP_404_NOT_FOUND,
        registry.Conflict: status.HTTP_409_CONFLICT,
        registry.Invalid: status.HTTP_400_BAD_REQUEST,
    }.get(type(exc), status.HTTP_400_BAD_REQUEST)
    return HTTPException(code, str(exc))


def _usage(db: Session) -> dict[uuid.UUID, dict[str, Any]]:
    rows = db.execute(text("SELECT * FROM admin_type_usage()")).mappings().all()
    return {r["type_id"]: dict(r) for r in rows}


def _row(type_: InvoiceType, active: int | None, usage: dict[str, Any] | None) -> dict[str, Any]:
    usage = usage or {}
    recent = int(usage.get("recent_count") or 0)
    flagged = int(usage.get("recent_needs_review") or 0)
    return {
        "key": type_.key,
        "display_name": type_.display_name,
        "family": type_.family,
        "origin": type_.origin,
        "status": type_.status,
        "active_version": active,
        "documents_processed": int(usage.get("documents_processed") or 0),
        "recent_documents": recent,
        "needs_review_pct": round(100 * flagged / recent, 1) if recent else None,
        "last_used_at": usage.get("last_used_at"),
    }


@router.get("/types", response_model=list[TypeRow])
def list_types(admin: AdminUser, db: UserDB) -> list[dict[str, Any]]:
    rows = db.execute(
        select(InvoiceTypeVersion.type_id, InvoiceTypeVersion.version).where(
            InvoiceTypeVersion.is_active
        )
    )
    active = {type_id: number for type_id, number in rows}
    usage = _usage(db)
    types = db.scalars(select(InvoiceType).order_by(InvoiceType.family, InvoiceType.key))
    return [_row(t, active.get(t.id), usage.get(t.id)) for t in types]


@router.get("/types/samples", response_model=list[SampleOut])
def list_samples(admin: AdminUser, db: UserDB) -> list[SampleOut]:
    """The admin's own invoices, newest first: row-level security limits the query to them."""
    rows = db.execute(
        select(Invoice, Merchant.name, InvoiceType.key, InvoiceTypeVersion.version)
        .outerjoin(Merchant, Merchant.id == Invoice.merchant_id)
        .outerjoin(InvoiceTypeVersion, InvoiceTypeVersion.id == Invoice.type_version_id)
        .outerjoin(InvoiceType, InvoiceType.id == InvoiceTypeVersion.type_id)
        .where(Invoice.user_id == admin.id)
        .order_by(Invoice.created_at.desc(), Invoice.id)
        .limit(SAMPLE_LIMIT)
    ).all()
    return [
        SampleOut(
            document_id=invoice.document_id,
            invoice_id=invoice.id,
            merchant=merchant,
            date=invoice.date,
            currency=invoice.currency,
            grand_total=invoice.grand_total,
            type_key=key,
            type_version=number,
        )
        for invoice, merchant, key, number in rows
    ]


def _gate_out(gate: TypeVersionGate, numbers: dict[uuid.UUID, int]) -> GateOut:
    return GateOut(
        id=gate.id,
        status=gate.status,
        baseline_version=numbers.get(gate.baseline_version_id)
        if gate.baseline_version_id
        else None,
        tolerance=gate.tolerance,
        scores=gate.scores,
        error=gate.error,
        override_reason=gate.override_reason,
        created_at=gate.created_at,
        finished_at=gate.finished_at,
        overridden_at=gate.overridden_at,
    )


def _version_out(
    version: InvoiceTypeVersion,
    gate: TypeVersionGate | None,
    numbers: dict[uuid.UUID, int],
) -> VersionOut:
    out = VersionOut.model_validate(version, from_attributes=True)
    out.gate = _gate_out(gate, numbers) if gate is not None else None
    return out


def _detail(db: Session, type_: InvoiceType) -> dict[str, Any]:
    versions = registry.versions_of(db, type_)
    active = next((v.version for v in versions if v.is_active), None)
    numbers = {v.id: v.version for v in versions}
    latest = gates.latest_gates(db, list(numbers))
    return {
        **_row(type_, active, _usage(db).get(type_.id)),
        "merchant_or_bank": type_.merchant_or_bank,
        "country": type_.country,
        "category": type_.category_or_account_type,
        "doc_kind": type_.doc_kind,
        "versions": [_version_out(v, latest.get(v.id), numbers) for v in versions],
        "aliases": [AliasOut(id=a.id, alias=a.alias) for a in registry.aliases_of(db, type_)],
    }


@router.get("/types/{key}", response_model=TypeDetail, responses={404: {}})
def get_type(key: Key, admin: AdminUser, db: UserDB) -> dict[str, Any]:
    try:
        return _detail(db, registry.get_type(db, key))
    except registry.RegistryError as exc:
        raise _fail(exc) from None


@router.get(
    "/types/{key}/diff", response_model=DiffOut, response_model_by_alias=True, responses={404: {}}
)
def diff_versions(
    key: Key,
    admin: AdminUser,
    db: UserDB,
    from_: Annotated[int, Query(alias="from", ge=1)],
    to: Annotated[int, Query(ge=1)],
) -> DiffOut:
    try:
        type_ = registry.get_type(db, key)
        old, new = registry.get_version(db, type_, from_), registry.get_version(db, type_, to)
    except registry.RegistryError as exc:
        raise _fail(exc) from None
    changes = registry.diff(old, new)
    return DiffOut(
        from_version=from_, to_version=to, prompt=changes["prompt"], schema_=changes["schema"]
    )


@router.post(
    "/types/{key}/versions",
    response_model=VersionOut,
    status_code=status.HTTP_201_CREATED,
    responses={400: {}, 404: {}},
)
def create_version(key: Key, body: NewVersionRequest, admin: AdminUser) -> InvoiceTypeVersion:
    with registry.system_session() as db:
        try:
            type_ = registry.get_type(db, key)
            version = registry.create_version(
                db, type_, body.base_version, body.prompt, body.schema_ext
            )
        except registry.RegistryError as exc:
            raise _fail(exc) from None
        record(
            db,
            admin,
            AuditAction.TYPE_VERSION_CREATE,
            details={"key": key, "version": version.version, "from_version": body.base_version},
        )
        db.commit()
        return version


@router.post(
    "/types/{key}/versions/{number}/activate",
    response_model=GateOut,
    status_code=status.HTTP_202_ACCEPTED,
    responses={404: {}, 409: {}, 503: {}},
)
def activate_version(key: Key, number: Number, admin: AdminUser) -> GateOut:
    """Start the regression gate. The version is switched on by the worker if it passes."""
    with registry.system_session() as db:
        try:
            gate = gates.request_activation(db, admin, key, number)
        except registry.RegistryError as exc:
            raise _fail(exc) from None
        gate_id = gate.id
        db.commit()
    try:
        gates.run_gate.apply_async(args=(str(gate_id),), queue=gates.QUEUE)
    except Exception as exc:  # noqa: BLE001 - the broker is down: don't leave it `testing`
        gates.mark_unqueued(gate_id, type(exc).__name__)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Couldn't start the test. Try again."
        ) from None
    with registry.system_session() as db:
        gate = db.get_one(TypeVersionGate, gate_id)
        numbers = {v.id: v.version for v in registry.versions_of(db, registry.get_type(db, key))}
        return _gate_out(gate, numbers)


@router.post(
    "/types/{key}/versions/{number}/override",
    response_model=SwitchOut,
    responses={404: {}, 409: {}},
)
def override_version(
    key: Key, number: Number, body: OverrideRequest, admin: AdminUser
) -> SwitchOut:
    """Switch on a version its test refused, with the admin's reason (audit-logged)."""
    with registry.system_session() as db:
        try:
            switch = gates.override(db, admin, key, number, body.reason)
        except registry.RegistryError as exc:
            raise _fail(exc) from None
        db.commit()
    return SwitchOut(previous_version=switch.previous, active_version=switch.current)


@router.post("/types/{key}/rollback", response_model=SwitchOut, responses={404: {}, 409: {}})
def rollback_version(key: Key, admin: AdminUser) -> SwitchOut:
    with registry.system_session() as db:
        try:
            switch = registry.rollback(db, key)
        except registry.RegistryError as exc:
            raise _fail(exc) from None
        record(
            db,
            admin,
            AuditAction.TYPE_ROLLBACK,
            details={"key": key, "from_version": switch.previous, "to_version": switch.current},
        )
        db.commit()
    return SwitchOut(previous_version=switch.previous, active_version=switch.current)


@router.post(
    "/types/{key}/versions/{number}/test",
    response_model=TestStarted,
    status_code=status.HTTP_202_ACCEPTED,
    responses={404: {}, 409: {}},
)
def test_version(
    key: Key, number: Number, body: TestRequest, admin: AdminUser, db: UserDB
) -> TestStarted:
    try:
        type_ = registry.get_type(db, key)
        version = registry.get_version(db, type_, number)
    except registry.RegistryError as exc:
        raise _fail(exc) from None
    if type_.family != TypeFamily.INVOICE.value:
        raise HTTPException(status.HTTP_409_CONFLICT, NOT_AN_INVOICE_TYPE)
    # Row-level security: only the admin's own invoices are visible here.
    owned = db.scalar(
        select(Invoice.id).where(
            Invoice.document_id == body.document_id, Invoice.user_id == admin.id
        )
    )
    if owned is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, SAMPLE_NOT_FOUND)
    version_id = version.id
    db.commit()  # end the read transaction before the task runs (inline in tests)
    return TestStarted(test_id=start_test(admin.id, body.document_id, version_id))


@router.post(
    "/types/{key}/aliases",
    response_model=AliasOut,
    status_code=status.HTTP_201_CREATED,
    responses={400: {}, 404: {}, 409: {}},
)
def add_alias(key: Key, body: AliasRequest, admin: AdminUser) -> AliasOut:
    with registry.system_session() as db:
        try:
            alias = registry.add_alias(db, key, body.alias)
        except registry.RegistryError as exc:
            raise _fail(exc) from None
        record(db, admin, AuditAction.TYPE_ALIAS_ADD, details={"key": key, "alias": alias.alias})
        db.commit()
        return AliasOut(id=alias.id, alias=alias.alias)


@router.delete(
    "/types/{key}/aliases/{alias_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {}},
)
def remove_alias(key: Key, alias_id: uuid.UUID, admin: AdminUser) -> None:
    with registry.system_session() as db:
        try:
            alias: InvoiceTypeAlias = registry.remove_alias(db, key, alias_id)
        except registry.RegistryError as exc:
            raise _fail(exc) from None
        record(db, admin, AuditAction.TYPE_ALIAS_REMOVE, details={"key": key, "alias": alias.alias})
        db.commit()


@router.get("/type-tests/{test_id}", response_model=TestResult, responses={404: {}})
def get_test(test_id: uuid.UUID, admin: AdminUser) -> TestResult:
    result = read_result(test_id, admin.id)
    if result is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, TEST_NOT_FOUND)
    result.pop("owner_id", None)
    return TestResult.model_validate(result)

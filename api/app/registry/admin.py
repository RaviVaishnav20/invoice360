"""The admin's changes to the type registry (S-10.3, architecture §5.2, §12).

- **New version:** the admin edits a version's prompt and extension schema, and the result is
  saved as the type's next version number, switched off. A saved version is never changed (a
  database trigger refuses it), so every edit is a new version.
- **Activate:** any version becomes the type's one active version (`activation = manual`).
- **Roll back:** the active version is switched off and marked rolled back, and the newest earlier
  version that was never rolled back becomes active (`activation = rollback`). With none, the type
  is left with no active version, so its documents use the generic extractor (S-11.4).
- **Aliases:** added and removed; resolution matches them by normalised form.

The registry tables accept writes only from an unscoped (system) session
(`app.rls.enable_system_write_only`), so every function here needs one: `system_session()`. The
caller writes the audit entry in the same session and commits, so a change and its entry succeed
or fail together. Activate and roll back lock the type's row first, so two admins can't leave a
type with no active version, or two.

`make seed-types` leaves these choices alone: it never switches on a version over one the admin
activated, nor a version that was rolled back (`app.registry.seed._activate_newest_seeded`).
"""

import difflib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_sessionmaker, scoped_user_id
from app.extraction.schema import CATEGORIES, compose_schema, load_base, load_category
from app.llm.base import LLMConfigError
from app.llm.schema_adapter import to_strict
from app.models import (
    Activation,
    InvoiceType,
    InvoiceTypeAlias,
    InvoiceTypeVersion,
    ProposalStatus,
    TypeProposal,
)
from app.pipeline.save import normalise_merchant_name
from app.registry.seed import GENERIC_MERCHANT

MAX_PROMPT_LENGTH = 50_000
PLACEHOLDERS = ("{category}", "{region_rules}")


class RegistryError(Exception):
    """A change the admin asked for that can't be made. The message is short and safe to show."""


class NotFound(RegistryError):
    pass


class Conflict(RegistryError):
    pass


class Invalid(RegistryError):
    pass


@contextmanager
def system_session() -> Iterator[Session]:
    """An unscoped session: the only kind that may write the registry tables."""
    with get_sessionmaker()() as session:
        if scoped_user_id(session) is not None:  # pragma: no cover - a new session never is
            raise RuntimeError("expected an unscoped session")
        yield session


def get_type(db: Session, key: str, *, lock: bool = False) -> InvoiceType:
    query = select(InvoiceType).where(InvoiceType.key == key)
    if lock:
        query = query.with_for_update()
    type_ = db.scalars(query).one_or_none()
    if type_ is None:
        raise NotFound("No type with this key.")
    return type_


def versions_of(db: Session, type_: InvoiceType) -> list[InvoiceTypeVersion]:
    """Every version of the type, oldest first."""
    return list(
        db.scalars(
            select(InvoiceTypeVersion)
            .where(InvoiceTypeVersion.type_id == type_.id)
            .order_by(InvoiceTypeVersion.version)
        )
    )


def get_version(db: Session, type_: InvoiceType, number: int) -> InvoiceTypeVersion:
    version = db.scalars(
        select(InvoiceTypeVersion).where(
            InvoiceTypeVersion.type_id == type_.id, InvoiceTypeVersion.version == number
        )
    ).one_or_none()
    if version is None:
        raise NotFound(f"{type_.key} has no version {number}.")
    return version


# --- New version ---


def check_prompt(prompt: str) -> str:
    text = prompt.strip()
    if not text:
        raise Invalid("Enter a prompt.")
    if len(text) > MAX_PROMPT_LENGTH:
        raise Invalid(f"The prompt is longer than {MAX_PROMPT_LENGTH:,} characters.")
    missing = [p for p in PLACEHOLDERS if p not in text]
    if missing:
        raise Invalid(f"The prompt must keep {' and '.join(missing)}.")
    return text


def check_schema_ext(type_: InvoiceType, schema_ext: Any) -> dict[str, Any] | None:
    """The extension schema, checked: a JSON object (or none) that joins the type's base and
    category layers into a valid JSON Schema that both providers accept."""
    if schema_ext is None:
        return None
    if not isinstance(schema_ext, dict):
        raise Invalid("The extension schema must be a JSON object.")
    if not schema_ext:
        return None
    schemas_path = get_settings().schemas_path
    category = type_.category_or_account_type
    layer = load_category(schemas_path, category) if category in CATEGORIES else None
    composed = compose_schema(load_base(schemas_path), layer, schema_ext)
    try:
        Draft202012Validator.check_schema(composed)
    except SchemaError:
        raise Invalid("The extension schema isn't a valid JSON Schema.") from None
    try:
        to_strict(composed)
    except LLMConfigError:
        raise Invalid(
            "The extension schema doesn't join the base and category layers "
            "(a field may have two types)."
        ) from None
    return schema_ext


def create_version(
    db: Session, type_: InvoiceType, base: int, prompt: str, schema_ext: Any
) -> InvoiceTypeVersion:
    """Save the edit as the type's next version, switched off. Hints, examples and model
    preference are copied from version `base`. The caller commits."""
    source = get_version(db, type_, base)
    text = check_prompt(prompt)
    extension = check_schema_ext(type_, schema_ext)
    if text == source.prompt and extension == source.schema_ext:
        raise Invalid(f"Nothing changed from version {base}.")
    get_type(db, type_.key, lock=True)  # two saves at once can't take the same number
    number = (
        db.scalar(
            select(func.max(InvoiceTypeVersion.version)).where(
                InvoiceTypeVersion.type_id == type_.id
            )
        )
        or 0
    ) + 1
    version = InvoiceTypeVersion(
        type_id=type_.id,
        version=number,
        prompt=text,
        schema_ext=extension,
        detection_hints=dict(source.detection_hints or {}),
        column_mapping=source.column_mapping,
        model_pref=source.model_pref,
        source=None,
    )
    db.add(version)
    db.flush()
    return version


# --- Activate and roll back ---


@dataclass(frozen=True)
class Switch:
    """Which version was active before a change, and which is now."""

    previous: int | None
    current: int | None  # None: no version is active, so the type's documents use generic


def _switch_off(db: Session, version: InvoiceTypeVersion | None) -> None:
    if version is not None and version.is_active:
        version.is_active = False
        db.flush()  # one active version per type: switch the old one off first


def activate(
    db: Session, key: str, number: int, activation: Activation = Activation.MANUAL
) -> Switch:
    """Make version `number` the type's active version, recording how (`manual` by the admin,
    `auto` after the background test, S-11.3). The caller commits."""
    type_ = get_type(db, key, lock=True)
    versions = versions_of(db, type_)
    target = next((v for v in versions if v.version == number), None)
    if target is None:
        raise NotFound(f"{key} has no version {number}.")
    active = next((v for v in versions if v.is_active), None)
    if active is target:
        raise Conflict(f"Version {number} is already active.")
    now = db.scalar(select(func.now()))
    _switch_off(db, active)
    target.is_active = True
    target.activation = activation.value
    target.activated_at = now
    target.rolled_back_at = None
    # A draft waiting for approval (S-36.7) is approved by switching it on.
    db.execute(
        update(TypeProposal)
        .where(TypeProposal.key == key, TypeProposal.status == ProposalStatus.APPROVAL.value)
        .values(status=ProposalStatus.ACTIVE.value, updated_at=now)
    )
    db.flush()
    return Switch(previous=active.version if active else None, current=number)


def rollback(db: Session, key: str, reason: dict[str, Any] | None = None) -> Switch:
    """Switch the active version off for good and go back to the newest earlier version that
    was never rolled back. With none, no version stays active and the type's documents use the
    generic extractor (S-11.4); a generic type itself always keeps a version. `reason` records who
    rolled it back (default `{"by": "admin"}`). The caller commits."""
    type_ = get_type(db, key, lock=True)
    versions = versions_of(db, type_)
    active = next((v for v in versions if v.is_active), None)
    if active is None:
        raise Conflict("No version is active, so there is nothing to roll back.")
    earlier = [v for v in versions if v.version < active.version and v.rolled_back_at is None]
    if not earlier and type_.merchant_or_bank == GENERIC_MERCHANT:
        raise Conflict(f"Version {active.version} has no earlier version to roll back to.")
    target = earlier[-1] if earlier else None
    now = db.scalar(select(func.now()))
    _switch_off(db, active)
    active.rolled_back_at = now
    active.rollback_reason = reason or {"by": "admin"}
    if target is not None:
        target.is_active = True
        target.activation = Activation.ROLLBACK.value
        target.activated_at = now
    db.flush()
    return Switch(previous=active.version, current=target.version if target else None)


# --- Aliases ---


def aliases_of(db: Session, type_: InvoiceType) -> list[InvoiceTypeAlias]:
    return list(
        db.scalars(
            select(InvoiceTypeAlias)
            .where(InvoiceTypeAlias.type_id == type_.id)
            .order_by(InvoiceTypeAlias.alias)
        )
    )


def add_alias(db: Session, key: str, alias: str) -> InvoiceTypeAlias:
    type_ = get_type(db, key)
    text = alias.strip()[:255]
    normalised = normalise_merchant_name(text)
    if not normalised:
        raise Invalid("Enter a name with letters or digits.")
    if any(a.normalised_alias == normalised for a in aliases_of(db, type_)):
        raise Conflict("This type already has that alias.")
    row = InvoiceTypeAlias(type_id=type_.id, alias=text, normalised_alias=normalised)
    db.add(row)
    db.flush()
    return row


def remove_alias(db: Session, key: str, alias_id: Any) -> InvoiceTypeAlias:
    type_ = get_type(db, key)
    row = db.get(InvoiceTypeAlias, alias_id)
    if row is None or row.type_id != type_.id:
        raise NotFound("No such alias on this type.")
    db.delete(row)
    db.flush()
    return row


# --- Diff ---


def _schema_text(schema: dict[str, Any] | None) -> str:
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) if schema else ""


def unified(before: str, after: str, old_name: str, new_name: str) -> list[str]:
    return list(
        difflib.unified_diff(
            before.splitlines(), after.splitlines(), old_name, new_name, lineterm=""
        )
    )


def diff(old: InvoiceTypeVersion, new: InvoiceTypeVersion) -> dict[str, list[str]]:
    """Unified diffs of the prompt and of the extension schema (as sorted, indented JSON)."""
    a, b = f"v{old.version}", f"v{new.version}"
    return {
        "prompt": unified(old.prompt, new.prompt, a, b),
        "schema": unified(_schema_text(old.schema_ext), _schema_text(new.schema_ext), a, b),
    }

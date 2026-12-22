"""Seed the type registry from versioned files (S-10.1, architecture §5.2).

`make seed-types` runs `python -m app.registry`, which reads `<SCHEMAS_PATH>/types/`:

- **Merchant and bank types:** `types/<key>/v<n>/` with `prompt.md` (the system prompt, with
  `{category}` and `{region_rules}` left for the extract stage), `hints.json` (display name,
  category, aliases, detection keywords) and, optionally, `schema.ext.json` (the type extension
  layer). The folder name is the type key, e.g. `amazon.ae.tax_invoice`.
- **Generic fallbacks:** `types/generic/v<n>/prompt.md` is one prompt shared by every fallback
  type, `generic.{country}.{category}` for each region (`ae`, `in`) and each category layer plus
  `general`. Version n of every fallback is `types/generic/v<n>`.
- **Generic statement fallbacks** (S-25.1): `types/generic_statement/v<n>/prompt.md` is one prompt
  shared by `generic.{country}.{account_type}` for each region and each statement account type
  (`bank_account`, `credit_card`), with `family = statement`.
- **Bank statement types:** `types/<bank>.<cc>.<account_type>/v<n>/`, like a merchant type, with
  `"family": "statement"` and an `account_type` in `hints.json`.

Seeding is idempotent and never changes a saved version:

- a missing type, version or alias is added; one that exists is left as it is;
- a version whose files changed after it was seeded is skipped with a warning (add a new version
  folder instead), and so is a file version whose number the generator or the admin already used;
- the newest seeded version becomes active when the type has no active version, or when the
  active one was itself switched on by seeding. A version the admin activated or rolled back to
  stays active, and a version that was rolled back is never switched on again by seeding.

It writes through an unscoped (system) session, the only kind the registry tables accept writes
from, and holds an advisory lock so two runs don't interleave.
"""

import argparse
import hashlib
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_sessionmaker, scoped_user_id
from app.extraction.schema import CATEGORIES, REGIONS
from app.extraction.statement_schema import STATEMENT_ACCOUNT_TYPES
from app.models import (
    Activation,
    InvoiceType,
    InvoiceTypeAlias,
    InvoiceTypeVersion,
    TypeFamily,
    TypeOrigin,
)
from app.models.type_registry import TYPE_KEY_PATTERN
from app.pipeline.save import normalise_merchant_name

log = logging.getLogger(__name__)

TYPES_DIR = "types"
GENERIC_DIR = "generic"
GENERIC_STATEMENT_DIR = "generic_statement"
GENERIC_MERCHANT = "generic"
GENERAL_CATEGORY = "general"  # the fallback for documents with no category layer
FALLBACK_CATEGORIES = (*sorted(CATEGORIES), GENERAL_CATEGORY)
FALLBACK_COUNTRIES = tuple(sorted(REGIONS))
FALLBACK_ACCOUNT_TYPES = tuple(sorted(STATEMENT_ACCOUNT_TYPES))

PROMPT_FILE = "prompt.md"
SCHEMA_FILE = "schema.ext.json"
HINTS_FILE = "hints.json"

_VERSION_DIR = re.compile(r"^v([1-9][0-9]*)$")
_KEY = re.compile(TYPE_KEY_PATTERN)
_LOCK_KEY = 1360_1001  # advisory lock: one seeding run at a time


class SeedError(Exception):
    """A seed file is missing or invalid; nothing is written."""


@dataclass(frozen=True)
class SeedVersion:
    """One version of one type, as read from the files."""

    key: str
    version: int
    prompt: str
    schema_ext: dict[str, Any] | None
    hints: dict[str, Any]
    source: str  # `types/<folder>/v<n>`
    sha256: str


@dataclass
class SeedReport:
    types_added: list[str] = field(default_factory=list)
    versions_added: list[str] = field(default_factory=list)
    aliases_added: int = 0
    activated: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# --- Reading the files ---


def fallback_key(country: str, category: str) -> str:
    """`generic.ae.grocery` for a region code and a category (or `general`)."""
    return f"{GENERIC_MERCHANT}.{country.lower()}.{category}"


def read_seed_files(schemas_path: Path) -> list[SeedVersion]:
    """Every type version under `<schemas_path>/types/`, sorted by key and version."""
    root = schemas_path / TYPES_DIR
    if not root.is_dir():
        raise SeedError(f"{root} not found; check SCHEMAS_PATH")
    seeds: list[SeedVersion] = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        if folder.name == GENERIC_DIR:
            seeds.extend(_read_generic(folder))
            continue
        if folder.name == GENERIC_STATEMENT_DIR:
            seeds.extend(_read_generic_statements(folder))
            continue
        if not _KEY.match(folder.name):
            raise SeedError(f"{TYPES_DIR}/{folder.name}: not a type key like amazon.ae.tax_invoice")
        for number, version_dir in _version_dirs(folder):
            seeds.append(_read_version(folder.name, number, version_dir))
    return sorted(seeds, key=lambda s: (s.key, s.version))


def _version_dirs(folder: Path) -> list[tuple[int, Path]]:
    found = []
    for child in folder.iterdir():
        match = _VERSION_DIR.match(child.name)
        if child.is_dir() and match:
            found.append((int(match.group(1)), child))
    if not found:
        raise SeedError(f"{TYPES_DIR}/{folder.name}: no v<n> folder")
    return sorted(found)


def _read_version(key: str, number: int, folder: Path) -> SeedVersion:
    where = f"{TYPES_DIR}/{key}/v{number}"
    prompt_bytes = _read(folder / PROMPT_FILE, where)
    hints_bytes = _read(folder / HINTS_FILE, where)
    schema_path = folder / SCHEMA_FILE
    schema_bytes = _read(schema_path, where) if schema_path.exists() else None

    hints = _json_object(hints_bytes, f"{where}/{HINTS_FILE}")
    _check_hints(hints, where)
    schema_ext = _json_object(schema_bytes, f"{where}/{SCHEMA_FILE}") if schema_bytes else None
    return SeedVersion(
        key=key,
        version=number,
        prompt=_prompt_text(prompt_bytes, where),
        schema_ext=schema_ext,
        hints=hints,
        source=where,
        sha256=_digest(
            (PROMPT_FILE, prompt_bytes), (HINTS_FILE, hints_bytes), (SCHEMA_FILE, schema_bytes)
        ),
    )


def _read_generic(folder: Path) -> list[SeedVersion]:
    seeds = []
    for number, version_dir in _version_dirs(folder):
        where = f"{TYPES_DIR}/{GENERIC_DIR}/v{number}"
        prompt_bytes = _read(version_dir / PROMPT_FILE, where)
        prompt = _prompt_text(prompt_bytes, where)
        digest = _digest((PROMPT_FILE, prompt_bytes))
        for country in FALLBACK_COUNTRIES:
            for category in FALLBACK_CATEGORIES:
                hints = {
                    "display_name": f"Generic {category} ({country})",
                    "category": category,
                    "fallback": True,
                }
                seeds.append(
                    SeedVersion(
                        key=fallback_key(country, category),
                        version=number,
                        prompt=prompt,
                        schema_ext=None,
                        hints=hints,
                        source=where,
                        sha256=digest,
                    )
                )
    return seeds


def _read_generic_statements(folder: Path) -> list[SeedVersion]:
    """`generic.{cc}.{account_type}` for every region and statement account type, from one
    shared prompt per version (S-25.1)."""
    seeds = []
    for number, version_dir in _version_dirs(folder):
        where = f"{TYPES_DIR}/{GENERIC_STATEMENT_DIR}/v{number}"
        prompt_bytes = _read(version_dir / PROMPT_FILE, where)
        prompt = _prompt_text(prompt_bytes, where)
        digest = _digest((PROMPT_FILE, prompt_bytes))
        for country in FALLBACK_COUNTRIES:
            for account_type in FALLBACK_ACCOUNT_TYPES:
                hints = {
                    "display_name": f"Generic {account_type} statement ({country})",
                    "family": TypeFamily.STATEMENT.value,
                    "account_type": account_type,
                    "fallback": True,
                }
                seeds.append(
                    SeedVersion(
                        key=fallback_key(country, account_type),
                        version=number,
                        prompt=prompt,
                        schema_ext=None,
                        hints=hints,
                        source=where,
                        sha256=digest,
                    )
                )
    return seeds


def _read(path: Path, where: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise SeedError(f"{where}: can't read {path.name} ({type(exc).__name__})") from None


def _prompt_text(data: bytes, where: str) -> str:
    prompt = data.decode("utf-8").strip()
    if not prompt:
        raise SeedError(f"{where}/{PROMPT_FILE} is empty")
    return prompt


def _json_object(data: bytes, where: str) -> dict[str, Any]:
    try:
        value = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise SeedError(f"{where}: not valid JSON (line {getattr(exc, 'lineno', '?')})") from None
    if not isinstance(value, dict):
        raise SeedError(f"{where}: must hold a JSON object")
    return value


def _check_hints(hints: dict[str, Any], where: str) -> None:
    name = hints.get("display_name")
    if not isinstance(name, str) or not name.strip():
        raise SeedError(f"{where}/{HINTS_FILE}: display_name is required")
    family = hints.get("family", TypeFamily.INVOICE.value)
    if family not in {f.value for f in TypeFamily}:
        raise SeedError(f"{where}/{HINTS_FILE}: family must be invoice or statement")
    category = hints.get("category")
    if family == TypeFamily.INVOICE and category not in FALLBACK_CATEGORIES:
        raise SeedError(f"{where}/{HINTS_FILE}: category must be one of {FALLBACK_CATEGORIES}")
    if family == TypeFamily.STATEMENT and hints.get("account_type") not in FALLBACK_ACCOUNT_TYPES:
        raise SeedError(
            f"{where}/{HINTS_FILE}: account_type must be one of {FALLBACK_ACCOUNT_TYPES}"
        )
    aliases = hints.get("aliases", [])
    if not isinstance(aliases, list) or not all(isinstance(a, str) for a in aliases):
        raise SeedError(f"{where}/{HINTS_FILE}: aliases must be a list of strings")


def _digest(*files: tuple[str, bytes | None]) -> str:
    sha = hashlib.sha256()
    for name, data in files:
        if data is not None:
            sha.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    return sha.hexdigest()


# --- Writing the rows ---


def seed_types(db: Session, schemas_path: Path) -> SeedReport:
    """Add what the files under `<schemas_path>/types/` hold and the database lacks. The caller
    commits. `db` must be an unscoped (system) session."""
    if scoped_user_id(db) is not None:
        raise RuntimeError("seed_types needs an unscoped (system) session")
    seeds = read_seed_files(schemas_path)  # every file is checked before anything is written
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK_KEY})
    report = SeedReport()

    by_key: dict[str, list[SeedVersion]] = {}
    for seed in seeds:
        by_key.setdefault(seed.key, []).append(seed)

    for key, versions in by_key.items():
        type_ = _ensure_type(db, key, versions[-1], report)
        for seed in versions:
            _ensure_version(db, type_, seed, report)
            report.aliases_added += _ensure_aliases(db, type_, seed.hints.get("aliases", []))
        _activate_newest_seeded(db, type_, report)
    db.flush()
    return report


def _ensure_type(db: Session, key: str, newest: SeedVersion, report: SeedReport) -> InvoiceType:
    existing = db.scalars(select(InvoiceType).where(InvoiceType.key == key)).one_or_none()
    if existing is not None:
        return existing  # its details may have been edited by the admin: leave them
    merchant, country, kind = key.split(".")
    hints = newest.hints
    family = hints.get("family", TypeFamily.INVOICE.value)
    type_ = InvoiceType(
        key=key,
        family=family,
        display_name=str(hints["display_name"]).strip()[:200],
        merchant_or_bank=merchant,
        country=country.upper(),
        category_or_account_type=hints.get("category") or hints.get("account_type"),
        doc_kind=None if merchant == GENERIC_MERCHANT else kind,
        origin=TypeOrigin.SEED.value,
    )
    db.add(type_)
    db.flush()
    report.types_added.append(key)
    return type_


def _ensure_version(db: Session, type_: InvoiceType, seed: SeedVersion, report: SeedReport) -> None:
    existing = db.scalars(
        select(InvoiceTypeVersion).where(
            InvoiceTypeVersion.type_id == type_.id, InvoiceTypeVersion.version == seed.version
        )
    ).one_or_none()
    label = f"{seed.key} v{seed.version}"
    if existing is None:
        db.add(
            InvoiceTypeVersion(
                type_id=type_.id,
                version=seed.version,
                prompt=seed.prompt,
                schema_ext=seed.schema_ext,
                detection_hints=seed.hints,
                few_shots=[],
                source=seed.source,
                source_sha256=seed.sha256,
            )
        )
        db.flush()
        report.versions_added.append(label)
    elif existing.source != seed.source:
        report.warnings.append(
            f"{label} already exists ({existing.source or 'not from a file'}); "
            f"{seed.source} was skipped: give it the next free number"
        )
    elif existing.source_sha256 != seed.sha256:
        report.warnings.append(
            f"{seed.source} changed after it was seeded; the saved version was kept. "
            "Put the change in a new version folder"
        )


def _ensure_aliases(db: Session, type_: InvoiceType, aliases: list[str]) -> int:
    rows = []
    for alias in aliases:
        normalised = normalise_merchant_name(alias)
        if normalised:
            rows.append(
                {"type_id": type_.id, "alias": alias.strip()[:255], "normalised_alias": normalised}
            )
    if not rows:
        return 0
    added = db.scalars(
        insert(InvoiceTypeAlias)
        .values(rows)
        .on_conflict_do_nothing(constraint="uq_invoice_type_aliases_type_alias")
        .returning(InvoiceTypeAlias.id)
    ).all()
    return len(added)


def _activate_newest_seeded(db: Session, type_: InvoiceType, report: SeedReport) -> None:
    versions = db.scalars(
        select(InvoiceTypeVersion)
        .where(InvoiceTypeVersion.type_id == type_.id)
        .order_by(InvoiceTypeVersion.version)
    ).all()
    active = next((v for v in versions if v.is_active), None)
    candidates = [
        v
        for v in versions
        if v.source is not None
        and v.source.startswith(f"{TYPES_DIR}/")
        and v.rolled_back_at is None
    ]
    if not candidates:
        return
    target = candidates[-1]
    if active is target:
        return
    if active is not None and (
        active.activation != Activation.SEED or active.version > target.version
    ):
        return
    if active is not None:
        active.is_active = False
        db.flush()  # one active version per type: switch the old one off first
    now = db.scalar(select(func.now()))
    target.is_active = True
    target.activation = Activation.SEED.value
    target.activated_at = now
    db.flush()
    report.activated.append(f"{type_.key} v{target.version}")


# --- Command line ---


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.registry", description="Seed invoice types from schemas/types/."
    )
    parser.add_argument("--schemas", type=Path, help="schemas folder (default: SCHEMAS_PATH)")
    args = parser.parse_args(argv)
    schemas_path = args.schemas or get_settings().schemas_path
    try:
        with get_sessionmaker()() as db:
            report = seed_types(db, schemas_path)
            db.commit()
            total_types = db.scalar(select(func.count()).select_from(InvoiceType))
            active = db.scalar(
                select(func.count())
                .select_from(InvoiceTypeVersion)
                .where(InvoiceTypeVersion.is_active)
            )
    except SeedError as exc:
        print(f"seed-types: {exc}", file=sys.stderr)
        return 1

    print(f"Types added: {len(report.types_added)} ({total_types} in total, {active} active)")
    print(f"Versions added: {len(report.versions_added)}")
    print(f"Aliases added: {report.aliases_added}")
    for label in report.activated:
        print(f"Activated: {label}")
    for warning in report.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    return 0

"""Type resolution: which registry type extracts an invoice (S-10.2, architecture §5.3).

Triage gives the merchant, platform, country and doc kind. `resolve_type` tries, in order:

1. **exact:** the key `{merchant}.{cc}.{doc_kind}` built from the merchant name or the platform,
   so platform "Amazon" on a UAE tax invoice is `amazon.ae.tax_invoice`;
2. **alias:** the normalised merchant name (or platform) is one of a type's aliases;
3. **fuzzy:** it scores at least `FUZZY_THRESHOLD` (rapidfuzz `token_sort_ratio`) against a type's
   aliases or merchant;
4. **fallback:** `generic.{cc}.{category}`, with `general` for a category that has no layer.

Steps 1-3 consider only invoice types of the document's country and doc kind ("Amazon" is an alias
of both `amazon.ae` and `amazon.in`, and a tax-invoice prompt doesn't fit an order screenshot).
Every step skips disabled types and types with no active version. When nothing matches, not even a
fallback (a country with no generic types, or a registry that was never seeded), it returns None
and the extract stage uses the generic prompt files.

Statements (S-25.1) resolve with `resolve_statement_type`, among statement types only: the type
already set on the statement's account, then the same exact, alias and fuzzy steps on the bank
name among the country's types of that account type (`bank_account` or `credit_card`), then
`generic.{cc}.{account_type}`.
"""

import logging
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from rapidfuzz import fuzz, process
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.extraction.schema import CATEGORIES
from app.models import InvoiceType, InvoiceTypeAlias, InvoiceTypeVersion, TypeFamily, TypeStatus
from app.pipeline.save import country_of, normalise_merchant_name
from app.registry.seed import GENERAL_CATEGORY, GENERIC_MERCHANT, fallback_key

log = logging.getLogger(__name__)

FUZZY_THRESHOLD = 90


class MatchedBy(StrEnum):
    EXACT = "exact"
    ALIAS = "alias"
    FUZZY = "fuzzy"
    FALLBACK = "fallback"


@dataclass(frozen=True)
class Resolution:
    """The type a document resolved to, and the active version it is extracted with."""

    key: str
    category: str | None  # the type's category (a layer name or `general`)
    matched_by: MatchedBy
    version_id: uuid.UUID
    version: int
    prompt: str
    schema_ext: dict[str, Any] | None
    source: str | None  # `types/<key>/v<n>` for seeded versions

    @property
    def provisional(self) -> bool:
        """True when the document has no type of its own yet (§5.4)."""
        return self.matched_by == MatchedBy.FALLBACK

    @property
    def prompt_version(self) -> str:
        """What `llm_calls.prompt_version` records for this version."""
        return self.source or f"types/{self.key}/v{self.version}"


@dataclass(frozen=True)
class _Candidate:
    type_: InvoiceType
    version: InvoiceTypeVersion
    names: frozenset[str]  # normalised aliases and merchant


def resolve_type(db: Session, triage: dict[str, Any]) -> Resolution | None:
    """The type and active version for a document triage described, or None."""
    country = country_of(triage, _text(triage.get("currency")))
    if country is None:
        return None
    candidates = _candidates(db, country, TypeFamily.INVOICE)
    doc_kind = _text(triage.get("doc_kind"))
    own = [
        c
        for c in candidates
        if doc_kind
        and c.type_.doc_kind == doc_kind
        and c.type_.merchant_or_bank != GENERIC_MERCHANT
    ]
    names = _names(triage.get("merchant_name"), triage.get("platform"))
    found = _match(own, names, country, doc_kind)
    if found is not None:
        return found

    category = triage.get("category")
    key = fallback_key(country, category if category in CATEGORIES else GENERAL_CATEGORY)
    return _fallback(candidates, key, country)


def resolve_statement_type(
    db: Session,
    banks: Sequence[str | None],
    country: str | None,
    account_type: str,
    preferred_key: str | None = None,
) -> Resolution | None:
    """The statement type and active version for a statement from a bank in `country`, read as
    `account_type` (`bank_account` or `credit_card`), or None when there is none, not even a
    fallback. `banks` are the bank's names to try, in order (as the statement prints it, then as
    the user's account has it). `preferred_key` is the type already set on the statement's
    account: a bank type wins while it is enabled, of that account type and has an active version
    (a generic one doesn't, so a bank type that switches on later takes over)."""
    if country is None:
        return None
    country = country.upper()
    candidates = [
        c
        for c in _candidates(db, country, TypeFamily.STATEMENT)
        if c.type_.category_or_account_type == account_type
    ]
    if preferred_key is not None and not preferred_key.startswith(f"{GENERIC_MERCHANT}."):
        preferred = next((c for c in candidates if c.type_.key == preferred_key), None)
        if preferred is not None:
            return _resolution(preferred, MatchedBy.EXACT)
    own = [c for c in candidates if c.type_.merchant_or_bank != GENERIC_MERCHANT]
    found = _match(own, _names(*banks), country, account_type)
    if found is not None:
        return found
    return _fallback(candidates, fallback_key(country, account_type), country)


def _match(
    own: list[_Candidate], names: list[str], country: str, kind: str | None
) -> Resolution | None:
    """Steps 1-3 (exact key, alias, fuzzy) among a document's own candidate types."""
    if not own or not names or kind is None:
        return None
    keys = {c.type_.key: c for c in own}
    for name in names:
        for slug in _slugs(name):
            found = keys.get(f"{slug}.{country.lower()}.{kind}")
            if found is not None:
                return _resolution(found, MatchedBy.EXACT)
    for name in names:
        for c in own:  # sorted by key, so a name two types share resolves the same way
            if name in c.names:
                return _resolution(c, MatchedBy.ALIAS)
    choices = {(i, n): n for i, c in enumerate(own) for n in sorted(c.names)}
    for name in names:
        best = process.extractOne(
            name, choices, scorer=fuzz.token_sort_ratio, score_cutoff=FUZZY_THRESHOLD
        )
        if best is not None:
            index, _ = best[2]
            return _resolution(own[index], MatchedBy.FUZZY)
    return None


def _fallback(candidates: list[_Candidate], key: str, country: str) -> Resolution | None:
    fallback = next((c for c in candidates if c.type_.key == key), None)
    if fallback is None:
        log.info("resolve: no type and no fallback %s for a %s document", key, country)
        return None
    return _resolution(fallback, MatchedBy.FALLBACK)


def _candidates(db: Session, country: str, family: TypeFamily) -> list[_Candidate]:
    """Every enabled type of `family` and `country` with an active version, sorted by key."""
    rows = db.execute(
        select(InvoiceType, InvoiceTypeVersion)
        .join(InvoiceTypeVersion, InvoiceTypeVersion.type_id == InvoiceType.id)
        .where(
            InvoiceType.country == country,
            InvoiceType.family == family.value,
            InvoiceType.status == TypeStatus.ACTIVE.value,
            InvoiceTypeVersion.is_active,
        )
        .order_by(InvoiceType.key)
    ).all()
    if not rows:
        return []
    aliases: dict[uuid.UUID, set[str]] = {}
    for type_id, alias in db.execute(
        select(InvoiceTypeAlias.type_id, InvoiceTypeAlias.normalised_alias).where(
            InvoiceTypeAlias.type_id.in_([t.id for t, _ in rows])
        )
    ):
        aliases.setdefault(type_id, set()).add(alias)
    candidates = []
    for type_, version in rows:
        names = aliases.get(type_.id, set())
        merchant = normalise_merchant_name(type_.merchant_or_bank.replace("_", " "))
        if merchant:
            names = names | {merchant}
        candidates.append(_Candidate(type_, version, frozenset(names)))
    return candidates


def _resolution(candidate: _Candidate, matched_by: MatchedBy) -> Resolution:
    return resolution_of(candidate.type_, candidate.version, matched_by)


def resolution_of(
    type_: InvoiceType, version: InvoiceTypeVersion, matched_by: MatchedBy | None = None
) -> Resolution:
    """A `Resolution` for any version of a type, active or not: used by `resolve_type`, and by
    the admin's "Test on sample" (S-10.3), which reads a document with the version it picked.
    Without `matched_by`, a generic type counts as a fallback and any other as exact."""
    if matched_by is None:
        generic = type_.merchant_or_bank == GENERIC_MERCHANT
        matched_by = MatchedBy.FALLBACK if generic else MatchedBy.EXACT
    return Resolution(
        key=type_.key,
        category=type_.category_or_account_type,
        matched_by=matched_by,
        version_id=version.id,
        version=version.version,
        prompt=version.prompt,
        schema_ext=version.schema_ext,
        source=version.source,
    )


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _names(*values: Any) -> list[str]:
    """The normalised merchant name, then platform, without blanks or repeats."""
    names: list[str] = []
    for value in values:
        name = normalise_merchant_name(value) if isinstance(value, str) else ""
        if name and name not in names:
            names.append(name)
    return names


def _slugs(name: str) -> Iterable[str]:
    """Key forms of a normalised name: `emirates nbd` → `emiratesnbd`, `emirates_nbd`."""
    words = name.split()
    yield "".join(words)
    if len(words) > 1:
        yield "_".join(words)

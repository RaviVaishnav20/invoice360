"""Product names (S-19.1, architecture §11).

Each line item bought as a product (not a fee, service, dining or travel line) gets a product, so
the same milk bought as "Amul Taaza 1L" and "AMUL TONED MILK 1 LTR" is counted as one. For each
distinct raw name, by its normalised description (the alias, `categorise.normalise`), the first
of these that knows one wins:

1. an alias (`product_aliases`): this raw name was matched before, for any user;
2. exact: the name's key (brand and variant without size or pack words, `normalise.parse`) is a
   known product's key, word stems compared, so a key stored before stems were used ("tomatoes")
   is found by its singular (S-34.16);
3. fuzzy: a known product with a compatible unit is near-identical (rapidfuzz `token_sort_ratio`
   ≥ `SURE_SCORE`), and the words that differ are only spelling: a differing word with a digit
   ("s23"/"s24", "size 4"/"size 5") or an opposite ("salted"/"unsalted", "with"/"without")
   marks another variant, so that name goes to the AI instead (`differs_in_variant`);
4. AI: when some known products are similar but not near-identical (`token_set_ratio` ≥
   `UNCLEAR_SCORE`), one batched `product_match` call picks one of them or says it's new;
5. new: nothing similar is known, so a new product is made.

Every answer is written as an alias, so each raw name is matched once. Names are compared in
sorted order, and new products join the pool as they're made, so three spellings of one product in
the same invoice still find each other. The line's pack size and base unit come from its own
description. The AI call is best effort: if it fails, the names it was asked about stay without a
product and are tried again the next time. Descriptions are document content: they are sent to
the model wrapped as data, and never logged.

The global tables are written in a system session of their own (only an unscoped session may
write them). Running it again on the same invoice sets the same columns and adds no rows.
"""

import json
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz, process
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.categorise.service import normalise
from app.config import Stage, get_settings
from app.llm.base import JsonSchema, LLMConfigError, LLMError
from app.llm.router import CallContext, get_provider
from app.models import LineItem, MatchMethod, Product, ProductAlias, ProductUnit, PurchaseNature
from app.products.normalise import ParsedName, parse, stem_key
from app.products.recurring import keep_recurring_consumable
from app.registry.admin import system_session

log = logging.getLogger(__name__)

PROMPT_DIR = Path("product_match") / "v1"
PROMPT_VERSION = "product_match/v1"
SCHEMA_NAME = "product_match"
BATCH_SIZE = 50
SURE_SCORE = 92.0  # token_sort_ratio from which two keys are the same product without asking
UNCLEAR_SCORE = 55.0  # token_set_ratio from which a known product is worth asking about
CANDIDATES = 5  # known products offered to the model per name

# Lines of these purchase types aren't products (a delivery charge, a dish, a flight).
NOT_PRODUCTS = frozenset(
    {PurchaseNature.FEE, PurchaseNature.SERVICE, PurchaseNature.DINING, PurchaseNature.TRAVEL}
)
ALIAS = "alias"  # the source counted for a line found through an existing alias


@dataclass(frozen=True)
class Known:
    id: uuid.UUID
    key: str
    name: str
    unit: ProductUnit | None


# --- matching without AI -----------------------------------------------------------------------

# A differing word with one of these in front of the other word is its opposite ("unsalted").
_NEGATIONS = ("un", "non", "no")
# Words that name a variant when only one of two names has them.
_VARIANT_WORDS = frozenset(
    {"with", "without", "free", "less", "zero", "diet", "light", "lite", "low", "no", "non"}
)


def differs_in_variant(a: str, b: str) -> bool:
    """Whether keys `a` and `b`, however similar, may name different variants: a word only one
    has contains a digit, is a variant word, or is the other's opposite."""
    left, right = set(a.split()), set(b.split())
    only = left ^ right
    if any(any(c.isdigit() for c in word) or word in _VARIANT_WORDS for word in only):
        return True
    return any(
        x == f"{neg}{y}" or x == f"{neg}-{y}" for x in only for y in only for neg in _NEGATIONS
    )


def compatible(a: ProductUnit | None, b: ProductUnit | None) -> bool:
    return a is None or b is None or a == b


def candidates(parsed: ParsedName, pool: Sequence[Known]) -> list[tuple[Known, float]]:
    """Known products similar to `parsed` with a compatible unit, best first, with their
    `token_sort_ratio` (how close the whole key is)."""
    choices = [k for k in pool if compatible(k.unit, parsed.unit)]
    similar = process.extract(
        parsed.key,
        [k.key for k in choices],
        scorer=fuzz.token_set_ratio,
        score_cutoff=UNCLEAR_SCORE,
        limit=None,
    )
    scored = [
        (choices[i], fuzz.token_sort_ratio(parsed.key, choices[i].key), set_score)
        for _, set_score, i in similar
    ]
    scored.sort(key=lambda s: (-s[1], -s[2], s[0].key))
    return [(known, sort_score) for known, sort_score, _ in scored[:CANDIDATES]]


# --- prompt files and the AI call --------------------------------------------------------------


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str
    items: str
    schema: JsonSchema


@cache
def load_prompt(schemas_path: Path) -> Prompt:
    """The product_match prompt files in `<schemas_path>/product_match/v1/`."""
    folder = schemas_path / PROMPT_DIR
    try:
        return Prompt(
            system=(folder / "prompt.md").read_text(encoding="utf-8").strip(),
            user=(folder / "user.md").read_text(encoding="utf-8").strip(),
            items=(folder / "items.md").read_text(encoding="utf-8").strip(),
            schema=json.loads((folder / "schema.json").read_text(encoding="utf-8")),
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise LLMConfigError(
            f"could not read the product_match prompt in {folder} ({type(exc).__name__}); "
            "check SCHEMAS_PATH"
        ) from None


def _label(name: str, size: Any, unit: ProductUnit | None) -> str:
    if size is not None and unit is not None:
        return f"{name} ({size} {unit.value})"
    return f"{name} ({unit.value})" if unit is not None else name


@dataclass(frozen=True)
class Question:
    """One unclear name and the known products it might be."""

    alias: str
    parsed: ParsedName
    options: tuple[Known, ...]


def build_request(prompt: Prompt, questions: Sequence[Question]) -> tuple[str, str]:
    """System prompt and user message for one batch. Names and each name's options are numbered
    from 1; option 0 is "none of these"."""
    blocks = []
    for n, q in enumerate(questions, start=1):
        options = "\n".join(
            f"   {i}. {_label(k.name, None, k.unit)}" for i, k in enumerate(q.options, start=1)
        )
        blocks.append(f"{n}: {_label(q.parsed.name, q.parsed.pack_size, q.parsed.unit)}\n{options}")
    user = (
        prompt.user.replace("{count}", str(len(questions)))
        + "\n\n"
        + prompt.items.replace("{items}", "\n".join(blocks))
    )
    return prompt.system, user


def read_answer(answer: dict[str, Any], questions: Sequence[Question]) -> dict[str, Known | None]:
    """Alias → the chosen known product, or None for "a new product". Unknown item or option
    numbers are ignored (that name stays undecided); the first answer for an item wins."""
    out: dict[str, Known | None] = {}
    for entry in answer.get("items", []):
        item, match = entry.get("item"), entry.get("match")
        if not isinstance(item, int) or not isinstance(match, int):
            continue
        if not 1 <= item <= len(questions):
            continue
        q = questions[item - 1]
        if not 0 <= match <= len(q.options) or q.alias in out:
            continue
        out[q.alias] = q.options[match - 1] if match else None
    return out


def ask_model(
    questions: Sequence[Question], *, user_id: uuid.UUID, document_id: uuid.UUID | None
) -> dict[str, Known | None]:
    """Ask the product_match stage about `questions` in batches of `BATCH_SIZE`; a batch that
    fails is skipped (its names stay without a product)."""
    prompt = load_prompt(get_settings().schemas_path)
    context = CallContext(user_id=user_id, document_id=document_id, prompt_version=PROMPT_VERSION)
    out: dict[str, Known | None] = {}
    for start in range(0, len(questions), BATCH_SIZE):
        batch = list(questions[start : start + BATCH_SIZE])
        system, user = build_request(prompt, batch)
        try:
            answer, _ = get_provider(Stage.PRODUCT_MATCH).complete_structured(
                system,
                [{"role": "user", "content": user}],
                [],
                prompt.schema,
                SCHEMA_NAME,
                context=context,
            )
        except LLMError as exc:
            log.warning(
                "products: AI call for %d name(s) failed (%s); left without a product",
                len(batch),
                type(exc).__name__,
            )
            continue
        out.update(read_answer(answer, batch))
    return out


# --- the whole set of lines --------------------------------------------------------------------


@dataclass
class Result:
    """How many lines got their product each way, and how many were left without."""

    by_method: dict[str, int] = field(default_factory=dict)
    unmatched: int = 0  # product lines left without a product (an AI failure, or no AI)
    skipped: int = 0  # fee, service, dining and travel lines, and names with no words left
    asked: int = 0  # distinct names sent to the model


@dataclass
class _Run:
    """Matching state for one call: the pool of products and what's been decided."""

    pool: list[Known]
    by_key: dict[str, Known]  # by `stem_key`: old keys were saved before stems were used
    created: dict[str, tuple[Known, uuid.UUID | None]] = field(default_factory=dict)
    # alias → (product, method, prompt version when the model was asked)
    decided: dict[str, tuple[Known, MatchMethod, str | None]] = field(default_factory=dict)

    def new_product(self, parsed: ParsedName, category_id: uuid.UUID | None) -> Known:
        """A product for `parsed`'s key, made now unless the key is already in the pool."""
        if (known := self.by_key.get(stem_key(parsed.key))) is not None:
            return known
        known = Known(uuid.uuid4(), parsed.key, parsed.name or parsed.key, parsed.unit)
        self.pool.append(known)
        self.by_key[stem_key(known.key)] = known
        self.created[known.key] = (known, category_id)
        return known


def _load_pool(db: Session) -> list[Known]:
    rows = db.execute(select(Product.id, Product.key, Product.name, Product.unit)).all()
    return [Known(r.id, r.key, r.name, ProductUnit(r.unit) if r.unit else None) for r in rows]


def _save(run: _Run) -> dict[str, uuid.UUID]:
    """Write new products and every decided alias; returns alias → product id as stored (a name
    another worker matched first keeps its first answer)."""
    if not run.decided:
        return {}
    with system_session() as db:
        if run.created:
            db.execute(
                insert(Product)
                .values(
                    [
                        {
                            "id": k.id,
                            "key": k.key,
                            "name": k.name,
                            "unit": k.unit.value if k.unit else None,
                            "category_id": category_id,
                        }
                        for k, category_id in run.created.values()
                    ]
                )
                .on_conflict_do_nothing(index_elements=["key"])
            )
        # A key another worker made meanwhile: use its row.
        ids = dict(
            db.execute(
                select(Product.key, Product.id).where(
                    Product.key.in_({k.key for k, _, _ in run.decided.values()})
                )
            ).all()
        )
        rows = [
            {
                "alias": alias,
                "product_id": ids[known.key],
                "method": method.value,
                "prompt_version": prompt_version,
            }
            for alias, (known, method, prompt_version) in run.decided.items()
            if known.key in ids
        ]
        if rows:
            db.execute(insert(ProductAlias).values(rows).on_conflict_do_nothing())
        stored = dict(
            db.execute(
                select(ProductAlias.alias, ProductAlias.product_id).where(
                    ProductAlias.alias.in_(run.decided.keys())
                )
            ).all()
        )
        db.commit()
    return stored


def match_lines(
    db: Session,
    user_id: uuid.UUID,
    lines: Sequence[LineItem],
    *,
    document_id: uuid.UUID | None = None,
    use_ai: bool = True,
) -> Result:
    """Set `product_id`, `pack_size` and `pack_unit` on `lines` (rows of `user_id`, in `db`, a
    session scoped to that user). The caller commits."""
    result = Result()
    aliases: dict[uuid.UUID, str] = {}
    parsed: dict[str, ParsedName] = {}
    category_of: dict[str, uuid.UUID | None] = {}
    for line in lines:
        name = parse(line.description_raw or "")
        line.pack_size = name.pack_size
        line.pack_unit = name.unit.value if name.unit else None
        alias = normalise(line.description_raw or "")
        if line.purchase_nature in NOT_PRODUCTS or not name.key or not alias:
            line.product_id = None
            result.skipped += 1
            continue
        aliases[line.id] = alias
        parsed.setdefault(alias, name)
        if category_of.get(alias) is None:
            category_of[alias] = line.category_id

    found: dict[str, tuple[uuid.UUID, str]] = {}
    if parsed:
        for alias, product_id in db.execute(
            select(ProductAlias.alias, ProductAlias.product_id).where(
                ProductAlias.alias.in_(parsed.keys())
            )
        ).all():
            found[alias] = (product_id, ALIAS)

    todo = sorted(parsed.keys() - found.keys())
    if todo:
        pool = _load_pool(db)
        by_key: dict[str, Known] = {}
        for k in sorted(pool, key=lambda k: (k.key != stem_key(k.key), k.key)):
            by_key.setdefault(stem_key(k.key), k)  # a key already stemmed wins
        run = _Run(pool=pool, by_key=by_key)
        unclear: list[str] = []
        for alias in todo:
            name = parsed[alias]
            if (known := run.by_key.get(stem_key(name.key))) is not None:
                run.decided[alias] = (known, MatchMethod.EXACT, None)
                continue
            similar = candidates(name, run.pool)
            if (
                similar
                and similar[0][1] >= SURE_SCORE
                and not differs_in_variant(name.key, similar[0][0].key)
            ):
                run.decided[alias] = (similar[0][0], MatchMethod.FUZZY, None)
            elif similar:
                unclear.append(alias)
            else:
                product = run.new_product(name, category_of[alias])
                run.decided[alias] = (product, MatchMethod.NEW, None)

        if unclear and use_ai:
            # Options from the final pool: products made in this run count too.
            questions = [
                Question(a, parsed[a], tuple(k for k, _ in candidates(parsed[a], run.pool)))
                for a in unclear
            ]
            questions = [q for q in questions if q.options]
            result.asked = len(questions)
            answers = ask_model(questions, user_id=user_id, document_id=document_id)
            for alias in unclear:
                if alias not in answers:
                    continue
                chosen = answers[alias]
                if chosen is not None:
                    run.decided[alias] = (chosen, MatchMethod.AI, PROMPT_VERSION)
                else:
                    product = run.new_product(parsed[alias], category_of[alias])
                    run.decided[alias] = (product, MatchMethod.NEW, PROMPT_VERSION)

        stored = _save(run)
        for decided_alias, (_, how, _) in run.decided.items():
            if decided_alias in stored:
                found[decided_alias] = (stored[decided_alias], how.value)

    for line in lines:
        line_alias = aliases.get(line.id)
        if line_alias is None:
            continue
        hit = found.get(line_alias)
        if hit is None:
            line.product_id = None
            result.unmatched += 1
            continue
        line.product_id, source = hit
        result.by_method[source] = result.by_method.get(source, 0) + 1
    db.flush()
    return result


def match_invoice(
    db: Session,
    user_id: uuid.UUID,
    invoice_id: uuid.UUID,
    *,
    document_id: uuid.UUID | None = None,
    use_ai: bool = True,
    only_missing: bool = False,
) -> Result:
    """Match the invoice's line items to products (only those without one, if `only_missing`)."""
    query = select(LineItem).where(LineItem.invoice_id == invoice_id, LineItem.user_id == user_id)
    if only_missing:
        query = query.where(LineItem.product_id.is_(None))
    lines = db.scalars(query.order_by(LineItem.line_no)).all()
    result = match_lines(db, user_id, lines, document_id=document_id, use_ai=use_ai)
    keep_recurring_consumable(db, user_id, lines)  # S-19.2
    log.info(
        "products: invoice %s: %s, %d unmatched, %d skipped, %d asked",
        invoice_id,
        result.by_method,
        result.unmatched,
        result.skipped,
        result.asked,
    )
    return result

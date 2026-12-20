"""Line-item categorisation (S-13.2, architecture §11).

Every line item of an invoice gets a category from the tree (`categories`, S-13.1). For each item,
by its normalised description (`normalise`), the first of these that knows one wins:

1. the user's own override (`user_category_overrides`), from recategorising an item before;
2. a keyword rule (`schemas/item_category/v<n>/rules.json`);
3. the global cache (`item_category_cache`), filled from earlier AI answers for any user;
4. one batched `item_category` AI call (up to `BATCH_SIZE` distinct descriptions a call), whose
   answers are written to the cache, so each description is asked about once.

Each line records how it was chosen in `category_source`. A line the user set by hand (`user`)
is never changed. The AI call is best effort: if it fails, the items it was asked about stay
uncategorised, the error's class name is logged and the stage goes on. Descriptions are document
content: they are sent to the model wrapped as data, and never logged.

Running it again on the same invoice sets the same columns, never adds rows: the cache and
override tables have one row per description.
"""

import json
import logging
import re
import unicodedata
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy import Row, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from sqlalchemy.sql import FromClause

from app.categorise.nature import refresh_invoice_natures
from app.config import Stage, get_settings
from app.llm.base import JsonSchema, LLMConfigError, LLMError
from app.llm.router import CallContext, get_provider
from app.models import (
    Category,
    CategorySource,
    ItemCategoryCache,
    LineItem,
    UserCategoryOverride,
)
from app.registry.admin import system_session

CATEGORIES: FromClause = Category.__table__

log = logging.getLogger(__name__)

PROMPT_DIR = Path("item_category") / "v1"
PROMPT_VERSION = "item_category/v1"
SCHEMA_NAME = "item_category"
BATCH_SIZE = 100
DESCRIPTION_MAX = 255
PATH_SEPARATOR = " > "

_NOT_WORD = re.compile(r"[^\w]+")


def normalise(description: str) -> str:
    """The cache key for a description: Unicode-normalised, lower case, punctuation turned into
    spaces, spaces collapsed, cut to 255 characters. "AMUL TAAZA 1L" → "amul taaza 1l"."""
    text = unicodedata.normalize("NFKC", description).casefold()
    text = _NOT_WORD.sub(" ", text).replace("_", " ")
    return " ".join(text.split())[:DESCRIPTION_MAX].strip()


# --- the category tree -------------------------------------------------------------------------


@dataclass(frozen=True)
class TreeEntry:
    id: uuid.UUID
    path: tuple[str, ...]

    @property
    def label(self) -> str:
        return PATH_SEPARATOR.join(self.path)


@dataclass(frozen=True)
class Tree:
    """Every category with its full path, parents before children, siblings by position."""

    entries: tuple[TreeEntry, ...]

    def by_path(self) -> dict[tuple[str, ...], uuid.UUID]:
        return {tuple(p.casefold() for p in e.path): e.id for e in self.entries}

    def label_of(self, category_id: uuid.UUID) -> str | None:
        for entry in self.entries:
            if entry.id == category_id:
                return entry.label
        return None


def load_tree(db: Session, table: FromClause = CATEGORIES) -> Tree:
    """The category tree, read from `table` (`categories`, or its admin view for "view as")."""
    c = table.c
    rows = db.execute(select(c.id, c.parent_id, c.name).order_by(c.position, c.name)).all()
    children: dict[uuid.UUID | None, list[Row[Any, Any, Any]]] = {}
    for row in rows:
        children.setdefault(row.parent_id, []).append(row)
    entries: list[TreeEntry] = []

    def walk(parent: uuid.UUID | None, path: tuple[str, ...]) -> None:
        for row in children.get(parent, []):
            entries.append(TreeEntry(row.id, (*path, row.name)))
            walk(row.id, (*path, row.name))

    walk(None, ())
    return Tree(tuple(entries))


def category_labels(
    db: Session, ids: Iterable[uuid.UUID | None], table: FromClause = CATEGORIES
) -> dict[uuid.UUID, str]:
    """ "Parent > Child" labels for the given category ids (unknown ids are left out)."""
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    return {e.id: e.label for e in load_tree(db, table).entries if e.id in wanted}


# --- prompt files and keyword rules ------------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    path: tuple[str, ...]
    keywords: tuple[tuple[str, ...], ...]  # each keyword as its normalised words


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str
    items: str
    schema: JsonSchema
    rules: tuple[Rule, ...]


@cache
def load_prompt(schemas_path: Path) -> Prompt:
    """The item_category prompt files in `<schemas_path>/item_category/v1/`."""
    folder = schemas_path / PROMPT_DIR
    try:
        rules_file = json.loads((folder / "rules.json").read_text(encoding="utf-8"))
        return Prompt(
            system=(folder / "prompt.md").read_text(encoding="utf-8").strip(),
            user=(folder / "user.md").read_text(encoding="utf-8").strip(),
            items=(folder / "items.md").read_text(encoding="utf-8").strip(),
            schema=json.loads((folder / "schema.json").read_text(encoding="utf-8")),
            rules=tuple(
                Rule(
                    path=tuple(rule["category"]),
                    keywords=tuple(
                        tuple(normalise(k).split()) for k in rule["keywords"] if normalise(k)
                    ),
                )
                for rule in rules_file["rules"]
            ),
        )
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise LLMConfigError(
            f"could not read the item_category prompt in {folder} ({type(exc).__name__}); "
            "check SCHEMAS_PATH"
        ) from None


def _has_words(words: Sequence[str], keyword: Sequence[str]) -> bool:
    """`keyword`'s words appear in `words` next to each other, as whole words."""
    n = len(keyword)
    return any(tuple(words[i : i + n]) == tuple(keyword) for i in range(len(words) - n + 1))


def match_rule(
    description: str, rules: Sequence[Rule], by_path: dict[tuple[str, ...], uuid.UUID]
) -> uuid.UUID | None:
    """The category of the first rule with a keyword in the normalised `description`, if its
    category is still in the tree."""
    words = description.split()
    for rule in rules:
        category_id = by_path.get(tuple(p.casefold() for p in rule.path))
        if category_id is None:
            continue
        if any(_has_words(words, keyword) for keyword in rule.keywords):
            return category_id
    return None


# --- the AI call -------------------------------------------------------------------------------


def build_request(
    prompt: Prompt, tree: Tree, descriptions: Sequence[str]
) -> tuple[str, str, JsonSchema]:
    """System prompt, user message and schema for one batch. Categories and items are numbered
    from 1; the schema allows only the category numbers."""
    categories = "\n".join(f"{n}. {e.label}" for n, e in enumerate(tree.entries, start=1))
    system = prompt.system.replace("{categories}", categories)
    items = "\n".join(f"{n}: {d}" for n, d in enumerate(descriptions, start=1))
    user = (
        prompt.user.replace("{count}", str(len(descriptions)))
        + "\n\n"
        + prompt.items.replace("{items}", items)
    )
    schema = json.loads(json.dumps(prompt.schema))
    item = schema["properties"]["items"]["items"]["properties"]
    item["category"]["enum"] = list(range(1, len(tree.entries) + 1))
    return system, user, schema


def read_answer(
    answer: dict[str, Any], tree: Tree, descriptions: Sequence[str]
) -> dict[str, uuid.UUID]:
    """Description → category id from a batch answer. Unknown item or category numbers are
    ignored; the first answer for an item wins."""
    out: dict[str, uuid.UUID] = {}
    for entry in answer.get("items", []):
        item, category = entry.get("item"), entry.get("category")
        if not isinstance(item, int) or not isinstance(category, int):
            continue
        if not 1 <= item <= len(descriptions) or not 1 <= category <= len(tree.entries):
            continue
        out.setdefault(descriptions[item - 1], tree.entries[category - 1].id)
    return out


def ask_model(
    tree: Tree,
    descriptions: Sequence[str],
    *,
    user_id: uuid.UUID,
    document_id: uuid.UUID | None,
) -> dict[str, uuid.UUID]:
    """Ask the item_category stage about `descriptions` in batches of `BATCH_SIZE`; a batch that
    fails is skipped (its items stay uncategorised)."""
    prompt = load_prompt(get_settings().schemas_path)
    context = CallContext(user_id=user_id, document_id=document_id, prompt_version=PROMPT_VERSION)
    out: dict[str, uuid.UUID] = {}
    for start in range(0, len(descriptions), BATCH_SIZE):
        batch = list(descriptions[start : start + BATCH_SIZE])
        system, user, schema = build_request(prompt, tree, batch)
        try:
            answer, _ = get_provider(Stage.ITEM_CATEGORY).complete_structured(
                system,
                [{"role": "user", "content": user}],
                [],
                schema,
                SCHEMA_NAME,
                context=context,
            )
        except LLMError as exc:
            log.warning(
                "categorise: AI call for %d item(s) failed (%s); left uncategorised",
                len(batch),
                type(exc).__name__,
            )
            continue
        out.update(read_answer(answer, tree, batch))
    return out


def remember(answers: dict[str, uuid.UUID]) -> None:
    """Write AI answers to the global cache, in a system session of its own (only an unscoped
    session may write it). A description already cached keeps its first answer."""
    if not answers:
        return
    rows = [
        {"description": d, "category_id": c, "prompt_version": PROMPT_VERSION}
        for d, c in answers.items()
    ]
    with system_session() as db:
        db.execute(insert(ItemCategoryCache).values(rows).on_conflict_do_nothing())
        db.commit()


# --- the whole invoice -------------------------------------------------------------------------


@dataclass
class Result:
    """How many lines got their category from each source, and how many were left without."""

    by_source: dict[str, int] = field(default_factory=dict)
    uncategorised: int = 0
    asked: int = 0  # distinct descriptions sent to the model


def categorise_lines(
    db: Session,
    user_id: uuid.UUID,
    lines: Sequence[LineItem],
    *,
    document_id: uuid.UUID | None = None,
    use_ai: bool = True,
) -> Result:
    """Set `category_id` and `category_source` on `lines` (rows of `user_id`, in `db`, a session
    scoped to that user). Lines the user categorised by hand are left as they are. The caller
    commits."""
    result = Result()
    todo = [line for line in lines if line.category_source != CategorySource.USER]
    if not todo:
        return result
    tree = load_tree(db)
    if not tree.entries:
        log.info("categorise: no categories yet; %d line(s) left uncategorised", len(todo))
        result.uncategorised = len(todo)
        return result

    keys = {line.id: normalise(line.description_raw or "") for line in todo}
    wanted = {k for k in keys.values() if k}
    found: dict[str, tuple[uuid.UUID, CategorySource]] = {}

    for description, category_id in db.execute(
        select(UserCategoryOverride.description, UserCategoryOverride.category_id).where(
            UserCategoryOverride.user_id == user_id,
            UserCategoryOverride.description.in_(wanted),
        )
    ).all():
        found[description] = (category_id, CategorySource.OVERRIDE)

    rules = load_prompt(get_settings().schemas_path).rules
    by_path = tree.by_path()
    for description in wanted - found.keys():
        rule_category = match_rule(description, rules, by_path)
        if rule_category is not None:
            found[description] = (rule_category, CategorySource.RULE)

    missing = wanted - found.keys()
    if missing:
        for description, category_id in db.execute(
            select(ItemCategoryCache.description, ItemCategoryCache.category_id).where(
                ItemCategoryCache.description.in_(missing)
            )
        ).all():
            found[description] = (category_id, CategorySource.CACHE)

    to_ask = sorted(wanted - found.keys())
    if to_ask and use_ai:
        result.asked = len(to_ask)
        answers = ask_model(tree, to_ask, user_id=user_id, document_id=document_id)
        remember(answers)
        for description, category_id in answers.items():
            found[description] = (category_id, CategorySource.AI)

    for line in todo:
        hit = found.get(keys[line.id])
        if hit is None:
            # Not known now: keep what it had (an edit without AI must not wipe a category).
            if line.category_id is None:
                line.category_source = None
                result.uncategorised += 1
            continue
        line.category_id, source = hit
        line.category_source = source.value
        result.by_source[source.value] = result.by_source.get(source.value, 0) + 1
    db.flush()
    return result


def categorise_invoice(
    db: Session,
    user_id: uuid.UUID,
    invoice_id: uuid.UUID,
    *,
    document_id: uuid.UUID | None = None,
    use_ai: bool = True,
    only_missing: bool = False,
) -> Result:
    """Categorise the invoice's line items (only those without a category, if `only_missing`),
    then set the purchase nature of all of them."""
    query = select(LineItem).where(LineItem.invoice_id == invoice_id, LineItem.user_id == user_id)
    if only_missing:
        query = query.where(LineItem.category_id.is_(None))
    lines = db.scalars(query.order_by(LineItem.line_no)).all()
    result = categorise_lines(db, user_id, lines, document_id=document_id, use_ai=use_ai)
    refresh_invoice_natures(db, user_id, invoice_id)  # S-13.3: every item, not just the new ones
    log.info(
        "categorise: invoice %s: %s, %d uncategorised, %d asked",
        invoice_id,
        result.by_source,
        result.uncategorised,
        result.asked,
    )
    return result


def set_line_category(
    db: Session, user_id: uuid.UUID, line: LineItem, category_id: uuid.UUID | None
) -> None:
    """The user picked a category for one item: set it (source `user`) and remember it as their
    override for this description, so their later items with it get the same category. `None`
    leaves the item without a category (still the user's choice, so it isn't filled in again)
    and forgets the override. The caller commits."""
    key = normalise(line.description_raw or "")
    line.category_id = category_id
    line.category_source = CategorySource.USER.value  # also "none": later runs leave it alone
    if key:
        if category_id is None:
            db.execute(
                delete(UserCategoryOverride).where(
                    UserCategoryOverride.user_id == user_id,
                    UserCategoryOverride.description == key,
                )
            )
        else:
            statement = insert(UserCategoryOverride).values(
                user_id=user_id, description=key, category_id=category_id
            )
            db.execute(
                statement.on_conflict_do_update(
                    constraint="uq_user_category_overrides_user_id",
                    set_={"category_id": category_id, "updated_at": func.now()},
                )
            )
    db.flush()

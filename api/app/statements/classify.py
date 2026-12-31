"""Transaction types, categories and spend status (S-26.2, architecture §9.4, §10.1).

Each statement transaction, after its merchant is named (S-26.1), gets three things.

1. **Type** (`txn_type`, the list in §9.4). An instalment S-25.6 found stays one. Otherwise the
   first rule in `schemas/txn_type/v<n>/rules.json` that matches the row's direction, account
   type, channel, whether its merchant is known (and from the brand list), and the words of its
   description wins: salary, interest, the bank's fees, ATM cash, card bill payments, own-account
   wording, investments, wallet top-ups, loans paid into and out of a bank account (v2, S-34.19;
   v3 tries interest paid in and salary before loans, S-36.3), then card and POS purchases and
   refunds, and debit card payments at a listed brand. A row no rule knows goes to one batched
   `txn_type` AI call (up to `BATCH_SIZE` distinct items a call). A type the AI gave is kept on
   later runs; a row whose call failed stays without a type, and a later run asks again (`make
   classify-transactions`).
2. **Category**. Fees, and interest charged, go under "Bank and transfer fees"; cash withdrawals
   under "Cash"; money sent to others under "Transfers to others". A purchase, refund, wallet
   top-up or instalment gets its merchant's category: the category rules (merchant names, then
   keywords in the name), then the global cache (`merchant_categories`), then the same AI call
   ("Other" when it can't tell), whose answers are cached, so each merchant is asked about once.
   Income, transfers, card payments, investments and loans have no category.
   **The user's own choices come first (S-29.3):** a type the user gave the row ("Not mine", or
   the transaction screen) is kept, and so is a category they picked (`category_source` `user`).
   Then the user's merchant rules ("Always treat this merchant as…", `merchant_rules`, by the
   merchant's normalised name) give the type and/or category before the shared rules, the cache
   and the AI; a type from a rule counts as the user's (`txn_type_source` `user`).
3. **Spend status**, from the type (`app.statements.spend`).
4. **Transfer pairs** (S-27.1, `app.statements.transfers`): the user's own transfers and card bill
   payments, found again now that the types changed. A row a pair typed keeps that type here, and
   so does a row the user typed ("Not mine", S-27.3).
5. **Loans** (S-34.19, `app.loans.detect`): the user's loan rows grouped into loans again.

The model gets, per item, only the direction, the account type, the channel, the merchant name
and the description's words without numbers, VPAs or codes: never amounts, balances, references
or account numbers. The AI call is best effort: if it fails, the error's class name is logged and
the rows wait for a later run. Running it again on the same rows sets the same columns and adds no
rows. Descriptions are document content: never log them.
"""

import json
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy import and_, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.categorise.service import Tree, load_tree
from app.config import Stage, get_settings
from app.llm.base import JsonSchema, LLMConfigError, LLMError
from app.llm.router import CallContext, get_provider
from app.models import (
    MerchantCategory,
    MerchantRule,
    MerchantSource,
    Statement,
    Transaction,
    TxnType,
    TxnTypeSource,
)
from app.models.statement import Direction
from app.registry.admin import system_session
from app.statements import spend
from app.statements.merchants import is_code, normalise

log = logging.getLogger(__name__)

PROMPT_DIR = Path("txn_type") / "v3"
PROMPT_VERSION = "txn_type/v3"
SCHEMA_NAME = "txn_type"
BATCH_SIZE = 100
WORDS_MAX = 120  # the most of a description's words sent to the model
PATH_SEPARATOR = " > "

FEES = ("Bank and transfer fees",)
CASH = ("Cash",)
TO_OTHERS = ("Transfers to others",)
OTHER = ("Other",)
# Types whose category is their merchant's.
MERCHANT_TYPES = frozenset(
    {
        TxnType.PURCHASE.value,
        TxnType.REFUND.value,
        TxnType.WALLET_TOPUP.value,
        TxnType.INSTALMENT.value,
    }
)
# What the AI may answer: every type but `instalment`, which only S-25.6 finds.
AI_TYPES = frozenset(t.value for t in TxnType) - {TxnType.INSTALMENT.value}
KNOWN_MERCHANT = frozenset(
    {MerchantSource.RULE.value, MerchantSource.ALIAS.value, MerchantSource.AI.value}
)
INSTALMENT = TxnType.INSTALMENT.value
USER = TxnTypeSource.USER.value
USER_CATEGORY = "user"  # `transactions.category_source`: the user picked it
DEBIT = Direction.DEBIT.value


# --- the rules file and the prompt -------------------------------------------------------------


def _keywords(values: Sequence[str]) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(normalise(k).split()) for k in values if normalise(k))


@dataclass(frozen=True)
class TypeRule:
    type: TxnType
    direction: str | None
    account_type: str | None
    channels: frozenset[str] | None
    merchant_known: bool | None
    merchant_brand: bool | None
    keywords: tuple[tuple[str, ...], ...] | None


@dataclass(frozen=True)
class CategoryRule:
    path: tuple[str, ...]
    merchants: frozenset[str]  # case folded
    keywords: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class Prompt:
    system: str
    user: str
    items: str
    schema: JsonSchema
    types: tuple[TypeRule, ...]
    categories: tuple[CategoryRule, ...]


@cache
def load_prompt(schemas_path: Path) -> Prompt:
    """The txn_type prompt files and rules in `<schemas_path>/txn_type/v3/`."""
    folder = schemas_path / PROMPT_DIR
    try:
        rules = json.loads((folder / "rules.json").read_text(encoding="utf-8"))
        return Prompt(
            system=(folder / "prompt.md").read_text(encoding="utf-8").strip(),
            user=(folder / "user.md").read_text(encoding="utf-8").strip(),
            items=(folder / "items.md").read_text(encoding="utf-8").strip(),
            schema=json.loads((folder / "schema.json").read_text(encoding="utf-8")),
            types=tuple(
                TypeRule(
                    type=TxnType(rule["type"]),
                    direction=rule.get("direction"),
                    account_type=rule.get("account_type"),
                    channels=frozenset(rule["channels"]) if "channels" in rule else None,
                    merchant_known=rule.get("merchant_known"),
                    merchant_brand=rule.get("merchant_brand"),
                    keywords=_keywords(rule["keywords"]) if "keywords" in rule else None,
                )
                for rule in rules["types"]
            ),
            categories=tuple(
                CategoryRule(
                    path=tuple(rule["category"]),
                    merchants=frozenset(m.casefold() for m in rule.get("merchants", [])),
                    keywords=_keywords(rule.get("keywords", [])),
                )
                for rule in rules["categories"]
            ),
        )
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise LLMConfigError(
            f"could not read the txn_type prompt in {folder} ({type(exc).__name__}); "
            "check SCHEMAS_PATH"
        ) from None


def _has_words(words: Sequence[str], keyword: Sequence[str]) -> bool:
    n = len(keyword)
    return any(tuple(words[i : i + n]) == tuple(keyword) for i in range(len(words) - n + 1))


def _any_keyword(words: Sequence[str], keywords: Sequence[Sequence[str]]) -> bool:
    return any(_has_words(words, keyword) for keyword in keywords)


# --- a row's facts and the rules ---------------------------------------------------------------


@dataclass(frozen=True)
class Facts:
    """What the rules and the model see of one row."""

    direction: str
    account_type: str | None
    channel: str | None
    merchant: str | None  # the name S-26.1 gave, or its tidied text; None when it names none
    merchant_known: bool
    merchant_brand: bool  # named by the brand list: a business, never a person
    words: tuple[str, ...]  # the normalised description


def facts_of(row: Transaction, account_type: str | None) -> Facts:
    named = row.merchant if row.merchant_source != MerchantSource.NONE.value else None
    return Facts(
        direction=row.direction,
        account_type=account_type,
        channel=row.channel,
        merchant=named,
        merchant_known=row.merchant_source in KNOWN_MERCHANT,
        merchant_brand=row.merchant_source == MerchantSource.RULE.value,
        words=tuple(normalise(row.description_raw or "").split()),
    )


def type_by_rule(facts: Facts, rules: Sequence[TypeRule]) -> TxnType | None:
    """The type of the first rule whose every condition holds."""
    for rule in rules:
        if rule.direction is not None and rule.direction != facts.direction:
            continue
        if rule.account_type is not None and rule.account_type != facts.account_type:
            continue
        if rule.channels is not None and facts.channel not in rule.channels:
            continue
        if rule.merchant_known is not None and rule.merchant_known != facts.merchant_known:
            continue
        if rule.merchant_brand is not None and rule.merchant_brand != facts.merchant_brand:
            continue
        if rule.keywords is not None and not _any_keyword(facts.words, rule.keywords):
            continue
        return rule.type
    return None


def category_by_rule(merchant: str | None, rules: Sequence[CategoryRule]) -> tuple[str, ...] | None:
    """The category path for a merchant name: a rule naming it, then a keyword in it."""
    if not merchant:
        return None
    folded = merchant.casefold()
    for rule in rules:
        if folded in rule.merchants:
            return rule.path
    words = normalise(merchant).split()
    for rule in rules:
        if rule.keywords and _any_keyword(words, rule.keywords):
            return rule.path
    return None


def type_category(kind: str, direction: str) -> tuple[str, ...] | None:
    """The category a type gives by itself (not from the merchant)."""
    if kind == TxnType.FEE.value or (kind == TxnType.INTEREST.value and direction == DEBIT):
        return FEES
    if kind == TxnType.CASH_WITHDRAWAL.value:
        return CASH
    if kind == TxnType.SENT_TO_OTHERS.value:
        return TO_OTHERS
    return None


def has_category(kind: str | None, direction: str) -> bool:
    """A row of this type is given a category (it may add to spend)."""
    return kind in MERCHANT_TYPES or (
        kind is not None and type_category(kind, direction) is not None
    )


def merchant_pattern(facts: Facts) -> str:
    """The cache key for a row's merchant: its normalised name ("" when it names none)."""
    return normalise(facts.merchant or "")


# --- the AI call -------------------------------------------------------------------------------


def description_words(description: str | None) -> str:
    """The words of a description without numbers, codes or VPAs, cut to `WORDS_MAX`."""
    tokens = (description or "").replace("/", " ").replace("-", " ").split()
    kept = [
        t for t in tokens if "@" not in t and not is_code(t) and not any(c.isdigit() for c in t)
    ]
    return " ".join(kept)[:WORDS_MAX].strip()


def item_line(facts: Facts, description: str | None) -> str:
    """One item for the model: "debit, credit_card | pos | Cafe Nero | CAFE NERO DUBAI AE"."""
    return " | ".join(
        (
            f"{facts.direction}, {facts.account_type or 'unknown account'}",
            facts.channel or "-",
            " ".join((facts.merchant or "-").split())[:WORDS_MAX],
            description_words(description) or "-",
        )
    )


def build_request(prompt: Prompt, tree: Tree, items: Sequence[str]) -> tuple[str, str, JsonSchema]:
    """System prompt, user message and schema for one batch. Categories and items are numbered
    from 1; the schema allows only the category numbers (or null)."""
    categories = "\n".join(f"{n}. {e.label}" for n, e in enumerate(tree.entries, start=1))
    system = prompt.system.replace("{categories}", categories)
    lines = "\n".join(f"{n}: {item}" for n, item in enumerate(items, start=1))
    user = (
        prompt.user.replace("{count}", str(len(items)))
        + "\n\n"
        + prompt.items.replace("{items}", lines)
    )
    schema = json.loads(json.dumps(prompt.schema))
    item = schema["properties"]["items"]["items"]["properties"]
    item["category"]["enum"] = [*range(1, len(tree.entries) + 1), None]
    return system, user, schema


@dataclass(frozen=True)
class Answer:
    type: TxnType | None
    category_id: uuid.UUID | None


def read_answer(answer: dict[str, Any], tree: Tree, items: Sequence[str]) -> dict[str, Answer]:
    """Item line → the model's type and category. Unknown item numbers, types and categories are
    ignored; the first answer for an item wins."""
    out: dict[str, Answer] = {}
    for entry in answer.get("items", []):
        item, kind, category = entry.get("item"), entry.get("type"), entry.get("category")
        if not isinstance(item, int) or not 1 <= item <= len(items):
            continue
        txn_type = TxnType(kind) if kind in AI_TYPES else None
        category_id = (
            tree.entries[category - 1].id
            if isinstance(category, int) and 1 <= category <= len(tree.entries)
            else None
        )
        out.setdefault(items[item - 1], Answer(txn_type, category_id))
    return out


def ask_model(
    tree: Tree,
    items: Sequence[str],
    *,
    user_id: uuid.UUID,
    document_id: uuid.UUID | None,
) -> dict[str, Answer]:
    """Ask the txn_type stage about `items` in batches of `BATCH_SIZE`; a batch that fails is
    skipped (its rows wait for a later run)."""
    prompt = load_prompt(get_settings().schemas_path)
    context = CallContext(user_id=user_id, document_id=document_id, prompt_version=PROMPT_VERSION)
    out: dict[str, Answer] = {}
    for start in range(0, len(items), BATCH_SIZE):
        batch = list(items[start : start + BATCH_SIZE])
        system, user, schema = build_request(prompt, tree, batch)
        try:
            answer, _ = get_provider(Stage.TXN_TYPE).complete_structured(
                system,
                [{"role": "user", "content": user}],
                [],
                schema,
                SCHEMA_NAME,
                context=context,
            )
        except LLMError as exc:
            log.warning(
                "classify: AI call for %d item(s) failed (%s); left for a later run",
                len(batch),
                type(exc).__name__,
            )
            continue
        out.update(read_answer(answer, tree, batch))
    return out


def remember(answers: dict[str, uuid.UUID]) -> None:
    """Write merchant categories from AI answers to the global cache, in a system session of its
    own (only an unscoped session may write it). A merchant already cached keeps its first
    answer."""
    if not answers:
        return
    rows = [
        {"pattern": p, "category_id": c, "prompt_version": PROMPT_VERSION}
        for p, c in answers.items()
    ]
    with system_session() as db:
        db.execute(insert(MerchantCategory).values(rows).on_conflict_do_nothing())
        db.commit()


# --- rows --------------------------------------------------------------------------------------


@dataclass
class Result:
    """How many rows got their type from each source (`unknown`: none yet)."""

    by_source: dict[str, int] = field(default_factory=dict)
    asked: int = 0  # distinct items sent to the model


def lock_transactions(db: Session, user_id: uuid.UUID) -> None:
    """One change to the user's transaction types at a time (S-29.3). Classifying and pairing
    rewrite many of the user's rows, so two at once (a reclassify on the phone and another on the
    laptop, or the worker's run) would wait on each other's rows and deadlock. Released at commit
    or rollback; taking it again in the same transaction is free."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"transactions:{user_id}"},
    )


def needs_work(row: Transaction) -> bool:
    """The row has no type, no status, or a merchant's type without a category."""
    return (
        row.txn_type is None
        or row.spend_status is None
        or (row.txn_type in MERCHANT_TYPES and row.category_id is None)
    )


def needs_work_sql() -> Any:
    """SQL for `needs_work`."""
    return or_(
        Transaction.txn_type.is_(None),
        Transaction.spend_status.is_(None),
        and_(Transaction.txn_type.in_(MERCHANT_TYPES), Transaction.category_id.is_(None)),
    )


def forget_type(row: Transaction) -> None:
    """Drop a type and category the AI or a transfer pair gave, so they are worked out again (the
    row's description changed). Rule types are worked out again anyway; an instalment is
    S-25.6's."""
    if row.txn_type_source in (TxnTypeSource.AI.value, TxnTypeSource.PAIR.value):
        row.txn_type, row.txn_type_source = None, None
    if row.txn_type != INSTALMENT and row.category_source != USER_CATEGORY:
        row.category_id = None


def _account_types(db: Session, rows: Sequence[Transaction]) -> dict[uuid.UUID, str]:
    ids = {row.statement_id for row in rows}
    return dict(
        db.execute(select(Statement.id, Statement.account_type).where(Statement.id.in_(ids))).all()
    )


def classify_rows(
    db: Session,
    user_id: uuid.UUID,
    rows: Sequence[Transaction],
    *,
    document_id: uuid.UUID | None = None,
    use_ai: bool = True,
    pair: bool = True,
) -> Result:
    """Set the type, category and spend status of `rows` (of `user_id`, in `db`, a session scoped
    to that user), then the user's transfer pairs (S-27.1) unless `pair` is false. The caller
    commits."""
    result = Result()
    if not rows:
        return result
    lock_transactions(db, user_id)
    prompt = load_prompt(get_settings().schemas_path)
    tree = load_tree(db)
    by_path = tree.by_path()

    def category(path: tuple[str, ...] | None) -> uuid.UUID | None:
        return by_path.get(tuple(p.casefold() for p in path)) if path else None

    account_types = _account_types(db, rows)
    facts = {row.id: facts_of(row, account_types.get(row.statement_id)) for row in rows}
    patterns = {row.id: merchant_pattern(facts[row.id]) for row in rows}
    wanted = {p for p in patterns.values() if p}
    own_rules: dict[str, MerchantRule] = {}
    if wanted:
        own_rules = {
            rule.pattern: rule
            for rule in db.scalars(
                select(MerchantRule).where(
                    MerchantRule.user_id == user_id, MerchantRule.pattern.in_(wanted)
                )
            )
        }

    # 1. Types: an instalment stays one; then the user's say (on the row, then their merchant
    # rule); then a pair; then the rules, then an earlier AI answer.
    types: dict[uuid.UUID, tuple[str, str] | None] = {}
    for row in rows:
        own = own_rules.get(patterns[row.id])
        if row.txn_type == INSTALMENT:
            types[row.id] = (INSTALMENT, TxnTypeSource.RULE.value)
        elif row.txn_type is not None and row.txn_type_source == USER:
            types[row.id] = (row.txn_type, USER)  # the user said so
        elif own is not None and own.txn_type is not None:
            types[row.id] = (own.txn_type, USER)  # "Always treat this merchant as…"
        elif row.txn_type is not None and row.txn_type_source == TxnTypeSource.PAIR.value:
            types[row.id] = (row.txn_type, TxnTypeSource.PAIR.value)  # its pair settles it
        elif (hit := type_by_rule(facts[row.id], prompt.types)) is not None:
            types[row.id] = (hit.value, TxnTypeSource.RULE.value)
        elif row.txn_type is not None and row.txn_type_source == TxnTypeSource.AI.value:
            types[row.id] = (row.txn_type, TxnTypeSource.AI.value)
        else:
            types[row.id] = None

    # 2. The user's category: picked on the row, then their merchant rule.
    chosen: dict[uuid.UUID, uuid.UUID] = {}
    for row in rows:
        own = own_rules.get(patterns[row.id])
        if row.category_source == USER_CATEGORY and row.category_id is not None:
            chosen[row.id] = row.category_id
        elif own is not None and own.category_id is not None:
            chosen[row.id] = own.category_id

    # 3. Merchant categories: the rules, then the cache, then an earlier answer on the row.
    cached: dict[str, uuid.UUID] = {}
    if wanted:
        cached = dict(
            db.execute(
                select(MerchantCategory.pattern, MerchantCategory.category_id).where(
                    MerchantCategory.pattern.in_(wanted)
                )
            ).all()
        )
    merchant_category: dict[uuid.UUID, uuid.UUID | None] = {}
    for row in rows:
        merchant_category[row.id] = (
            chosen.get(row.id)
            or category(category_by_rule(facts[row.id].merchant, prompt.categories))
            or cached.get(patterns[row.id])
            or (row.category_id if row.txn_type in MERCHANT_TYPES else None)
        )

    # 4. The AI: rows without a type, or of a merchant's type without a category.
    lines: dict[uuid.UUID, str] = {}
    for row in rows:
        known = types[row.id]
        if known is None or (known[0] in MERCHANT_TYPES and merchant_category[row.id] is None):
            lines[row.id] = item_line(facts[row.id], row.description_raw)
    answers: dict[str, Answer] = {}
    if lines and use_ai:
        items = sorted(set(lines.values()))
        result.asked = len(items)
        answers = ask_model(tree, items, user_id=user_id, document_id=document_id)

    learnt: dict[str, uuid.UUID] = {}
    other = category(OTHER)
    for row in rows:
        answer = answers.get(lines[row.id]) if row.id in lines else None
        known = types[row.id]
        if known is None and answer is not None and answer.type is not None:
            known = (answer.type.value, TxnTypeSource.AI.value)
        row.txn_type, row.txn_type_source = known if known is not None else (None, None)
        if row.txn_type is None or not has_category(row.txn_type, row.direction):
            row.category_id, row.category_source = None, None
        elif row.category_source == USER_CATEGORY and row.category_id is not None:
            pass  # the user picked it
        elif row.id in chosen:
            row.category_id = chosen[row.id]
        elif row.txn_type in MERCHANT_TYPES:
            found = merchant_category[row.id]
            if found is None and answer is not None:
                found = answer.category_id or other
                if found is not None and patterns[row.id]:
                    learnt.setdefault(patterns[row.id], found)
            row.category_id, row.category_source = found, None
        else:
            row.category_id = category(type_category(row.txn_type, row.direction))
            row.category_source = None
        source = row.txn_type_source or "unknown"
        result.by_source[source] = result.by_source.get(source, 0) + 1
    remember(learnt)
    db.flush()
    spend.apply(db, user_id, rows)
    if pair:
        from app.statements.transfers import refresh_pairs  # it types rows with this module

        refresh_pairs(db, user_id, use_ai=use_ai)
    from app.loans.detect import detect_loans  # it reads the types set here

    detect_loans(db, user_id)
    return result


def classify_statement(
    db: Session,
    statement: Statement,
    *,
    document_id: uuid.UUID | None = None,
    use_ai: bool = True,
    only_missing: bool = False,
) -> Result:
    """Classify a statement's transactions (only those that `needs_work`, if `only_missing`)."""
    query = select(Transaction).where(
        Transaction.statement_id == statement.id, Transaction.user_id == statement.user_id
    )
    if only_missing:
        query = query.where(needs_work_sql())
    rows = db.scalars(query.order_by(Transaction.row_no)).all()
    result = classify_rows(
        db, statement.user_id, rows, document_id=document_id or statement.document_id, use_ai=use_ai
    )
    log.info("classify: statement %s: %s, %d asked", statement.id, result.by_source, result.asked)
    return result

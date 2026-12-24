"""Undoing variant merges made before the variant guard (REVIEW H10, `make split-products`).

Before `differs_in_variant`, a name near-identical to a known product was merged with it even when
the two were different variants ("galaxy s24" into "galaxy s23", "unsalted" into "salted"). This
finds every alias saved that way (method `fuzzy`) that the guard now refuses, takes it off its
product for every user, and matches those line items again the way a new name is matched: unclear
names are asked of the AI, or wait without it. Merges the AI made are left alone. Running it again
finds nothing more to split.
"""

import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import delete, select

from app.categorise.service import normalise
from app.db import get_sessionmaker, user_session
from app.models import LineItem, MatchMethod, Product, ProductAlias, User
from app.products.backfill import BackfillResult, backfill
from app.products.normalise import parse
from app.products.service import differs_in_variant
from app.registry.admin import system_session

log = logging.getLogger(__name__)


@dataclass
class SplitResult:
    aliases: int = 0
    lines: int = 0
    matched: BackfillResult | None = None


def _merged_variants() -> dict[str, uuid.UUID]:
    """alias → its product, for every fuzzy alias the variant guard now refuses."""
    with system_session() as db:
        rows = db.execute(
            select(ProductAlias.alias, ProductAlias.product_id, Product.key)
            .join(Product, Product.id == ProductAlias.product_id)
            .where(ProductAlias.method == MatchMethod.FUZZY.value)
        ).all()
    return {
        alias: product_id
        for alias, product_id, key in rows
        if differs_in_variant(parse(alias).key, key)
    }


def _unlink_lines(user_id: uuid.UUID, bad: dict[str, uuid.UUID]) -> int:
    with user_session(user_id) as db:
        lines = db.scalars(select(LineItem).where(LineItem.product_id.in_(set(bad.values())))).all()
        unlinked = 0
        for line in lines:
            if bad.get(normalise(line.description_raw or "")) == line.product_id:
                line.product_id = None
                unlinked += 1
        db.commit()
    return unlinked


def split_variants(*, use_ai: bool = True) -> SplitResult:
    """Split variant merges off their products and match those line items again."""
    out = SplitResult()
    bad = _merged_variants()
    if not bad:
        return out
    with get_sessionmaker()() as db:
        user_ids = list(db.scalars(select(User.id).order_by(User.created_at)))
    # Lines first, then the aliases: an interrupted run still finds the aliases next time.
    for user_id in user_ids:
        out.lines += _unlink_lines(user_id, bad)
    with system_session() as db:
        db.execute(delete(ProductAlias).where(ProductAlias.alias.in_(bad.keys())))
        db.commit()
    out.aliases = len(bad)
    out.matched = backfill(use_ai=use_ai)
    log.info("products: split %d alias(es), %d line item(s)", out.aliases, out.lines)
    return out

"""What counts as a meal out (S-22.3, S-23.1, architecture §11).

An invoice is **dining** when its category is `restaurant`, or when its lines are mostly dining
(`purchase_nature = dining`). Trips use this to let meals join a trip; the Insights tab uses it
for dining spend, so the two always agree.
"""

from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Protocol

from app.models import PurchaseNature

RESTAURANT = "restaurant"  # invoices.extras.category of restaurants, cafes and food delivery


class Line(Protocol):
    @property
    def line_total(self) -> Decimal | None: ...

    @property
    def purchase_nature(self) -> str | None: ...


def mostly[L: Line](lines: Sequence[L], test: Callable[[L], bool]) -> bool:
    """Whether lines passing `test` make up more than half of the line totals (by size), or of
    the lines when no totals are printed."""
    weights = [
        (abs(line.line_total) if line.line_total is not None else Decimal(0), line)
        for line in lines
    ]
    total = sum((w for w, _ in weights), Decimal(0))
    if total == 0:
        return bool(lines) and sum(1 for line in lines if test(line)) * 2 > len(lines)
    return sum((w for w, line in weights if test(line)), Decimal(0)) * 2 > total


def is_dining(category: str | None, lines: Sequence[Line]) -> bool:
    return category == RESTAURANT or mostly(
        lines, lambda line: line.purchase_nature == PurchaseNature.DINING.value
    )

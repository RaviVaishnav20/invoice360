"""Sorting a paged list by a column the user clicked (S-34.13).

Paged lists sort on the server, so the whole list is in order and not only the page shown. The
list names the columns it allows; anything else is a 400, so a typo never quietly falls back to
the default order.
"""

from collections.abc import Collection
from typing import Annotated, Literal

from fastapi import HTTPException, Query
from fastapi import status as http
from sqlalchemy import ColumnElement

SortOrder = Literal["asc", "desc"]
ORDERS: tuple[SortOrder, ...] = ("asc", "desc")

SortParam = Annotated[str | None, Query(max_length=40, description="A column the list allows")]
OrderParam = Annotated[str | None, Query(max_length=4, description="asc or desc")]


def sort_choice(
    sort: str | None,
    order: str | None,
    allowed: Collection[str],
    default: tuple[str, SortOrder],
) -> tuple[str, SortOrder]:
    """The column and direction asked for, or `default` when neither is given."""
    if sort is not None and sort not in allowed:
        raise HTTPException(
            http.HTTP_400_BAD_REQUEST, f"Can't sort by {sort!r}: use one of {', '.join(allowed)}"
        )
    if order is not None and order not in ORDERS:
        raise HTTPException(http.HTTP_400_BAD_REQUEST, "order must be asc or desc")
    key = sort if sort is not None else default[0]
    direction: SortOrder = "asc" if order == "asc" else "desc" if order == "desc" else default[1]
    return key, direction


def ordered(column: ColumnElement[object], order: SortOrder) -> ColumnElement[object]:
    """`column` in `order`, with blanks last either way."""
    return column.asc().nulls_last() if order == "asc" else column.desc().nulls_last()

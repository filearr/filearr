"""Whitelisted server sort for offset-paged list endpoints (P9 ruling 7).

An endpoint names the keys a client may sort by, each mapped to a column or SQL
expression, plus its stable tiebreak column (the primary key). A request's
``sort``/``order`` become ``ORDER BY <col> <dir> NULLS LAST, <tiebreak> <dir>``:
NULLS LAST in both directions keeps never-set values at the bottom, and the
unique tiebreak makes the order total, so offset pages never repeat or skip a
row inside a run of ties. Anything off the whitelist is a 422 with the
structured ``{code: "bad_sort", message, allowed}`` detail the console branches
on — never a silent fallback.
"""

from __future__ import annotations

from collections.abc import Mapping

from fastapi import HTTPException, status
from sqlalchemy.sql.elements import ColumnElement

ORDERS = ("asc", "desc")


def _bad_sort(message: str, allowed: Mapping[str, object]) -> HTTPException:
    return HTTPException(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        {"code": "bad_sort", "message": message, "allowed": sorted(allowed)},
    )


def order_by(
    sort: str | None,
    order: str | None,
    *,
    columns: Mapping[str, ColumnElement],
    tiebreak: ColumnElement,
    default: str,
    default_order: str = "desc",
) -> list[ColumnElement]:
    """The ORDER BY clauses for ``sort``/``order``.

    ``sort`` absent → ``default``, keeping an endpoint's existing order for
    callers that send no sort (``order`` alone still applies to it). ``order``
    absent → ``asc`` with an explicit ``sort``, else ``default_order``. Keys
    and orders are case-sensitive exact matches.
    """
    if order is not None and order not in ORDERS:
        raise _bad_sort(f"order must be one of {', '.join(ORDERS)}", columns)
    if sort is None:
        key, direction = default, order or default_order
    else:
        if sort not in columns:
            raise _bad_sort(f"cannot sort by {sort!r}", columns)
        key, direction = sort, order or "asc"
    col = columns[key]
    if direction == "desc":
        return [col.desc().nulls_last(), tiebreak.desc()]
    return [col.asc().nulls_last(), tiebreak.asc()]

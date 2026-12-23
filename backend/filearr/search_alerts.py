"""Alerts for new files that match a saved search.

An administrator switches the alert on per saved search. Every few minutes the files
cataloged since the last look are put to Meilisearch together with the search's own
words and filters, so a match means the same as on the Search page, with two
differences: every word must match (the page also shows partial matches, lower down),
and meaning-based ("semantic") search is ignored, as it ranks but never excludes.

Which files are new comes from Postgres: item ids are UUIDv7, so they are in the order
the files were cataloged. A file is looked at once its contents have been read (its
``quick_hash`` is set): its metadata is complete only then. A new file still waiting for
that holds the later ones back, for a day at most, as some files can never be read.

Alerts name files from every library, whoever made the search. That is why only
administrators can switch them on.
"""

from __future__ import annotations

import inspect
import logging
import uuid
from datetime import UTC, datetime, timedelta

from pydantic import TypeAdapter
from sqlalchemy import select

from filearr import db
from filearr.models import Item, ItemStatus, SavedSearch

log = logging.getLogger("filearr.search_alerts")

#: Time for the search index to receive a file after its contents were read.
SETTLE = timedelta(minutes=10)
#: A file whose contents are not read by then does not hold the others back any longer.
GIVE_UP = timedelta(hours=24)
BATCH = 500
EXAMPLES = 5


def split_list(joined: str) -> list[str]:
    r"""Several values in one parameter: comma-joined, ``\,`` and ``\\`` escaped (as the
    console's ``listParam.ts``)."""
    out, cur, i = [], "", 0
    while i < len(joined):
        c = joined[i]
        if c == "\\" and joined[i + 1 : i + 2] in (",", "\\"):
            i += 1
            cur += joined[i]
        elif c == ",":
            out.append(cur)
            cur = ""
        else:
            cur += c
        i += 1
    return [v.strip() for v in [*out, cur] if v.strip()]


def compile_search(params: dict) -> tuple[str, list[str], list[str] | None]:
    """``(words, filter clauses, attributes to search)`` of flat ``/search`` parameters.
    Raises ``ValueError`` for parameters the search would refuse, or without conditions."""
    from filearr.api import search as api

    hints = inspect.get_annotations(api.search, eval_str=True)
    typed: dict = {}
    for name, value in params.items():
        if name not in api.SEARCH_PARAM_NAMES:
            raise ValueError(f"unknown search parameter {name!r}")
        if value is None or value == "":
            continue
        adapter = TypeAdapter(hints[name])
        if isinstance(value, str) and "list[" in str(hints[name]):
            value = split_list(value)
        typed[name] = adapter.validate_python(value)

    def pick(fn) -> dict:
        return {k: typed[k] for k in inspect.signature(fn).parameters if k in typed}

    filters = api.build_filters(**pick(api.build_filters))
    filters += api.compile_geo(**pick(api.compile_geo))[0]
    words = (typed.get("q") or "").strip()
    if not words and filters == api.build_filters():
        raise ValueError("this search has no conditions: every new file would match")
    return words, filters, api.SEARCH_IN_ATTRS.get(typed.get("search_in", "all"))


def _id_at(when: datetime) -> uuid.UUID:
    """The lowest UUIDv7 of that millisecond."""
    return uuid.UUID(int=(int(when.timestamp() * 1000) << 80) | (0x7 << 76) | (0x2 << 62))


async def _window_end(session, start: datetime, now: datetime) -> datetime:
    end = now - SETTLE
    waiting = (
        await session.execute(
            select(Item.first_seen)
            .where(
                Item.id >= _id_at(max(start, now - GIVE_UP)),
                Item.id < _id_at(end),
                Item.quick_hash.is_(None),
                *_countable(),
            )
            .order_by(Item.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    return end if waiting is None else min(end, waiting)


def _countable() -> tuple:
    return (
        Item.status == ItemStatus.active,
        Item.sidecar_of.is_(None),
        Item.symlink_target.is_(None),
    )


async def _new_files(session, start: datetime, end: datetime):
    """``{item id: (name, checksum)}`` in lists of at most ``BATCH``."""
    last = _id_at(start)
    while True:
        rows = (
            await session.execute(
                select(Item.id, Item.filename, Item.quick_hash)
                .where(
                    Item.id >= last, Item.id < _id_at(end),
                    Item.quick_hash.is_not(None), *_countable(),
                )
                .order_by(Item.id)
                .limit(BATCH + 1)
            )
        ).all()
        if rows:
            yield {str(r.id): (r.filename, r.quick_hash) for r in rows[:BATCH]}
        if len(rows) <= BATCH:
            return
        last = rows[BATCH].id


async def _matches(index, compiled, files: dict) -> list[str]:
    """Names of those ``files`` the search finds. The index cannot be asked for ids, but
    for checksums it can; files from before with the same one are dropped here."""
    from filearr.api.search import meili_quote

    words, filters, attributes = compiled
    hashes = ", ".join(f"'{meili_quote(h)}'" for h in sorted({h for _, h in files.values()}))
    extra = {"attributes_to_search_on": attributes} if attributes else {}
    found: set[str] = set()
    offset = 0
    while True:
        result = await index.search(
            words,
            filter=" AND ".join([*filters, f"quick_hash IN [{hashes}]"]),
            offset=offset,
            limit=1000,
            matching_strategy="all",
            attributes_to_retrieve=["id"],
            **extra,
        )
        found |= {h["id"] for h in result.hits}
        offset += len(result.hits)
        if len(result.hits) < 1000:
            return [name for i, (name, _) in files.items() if i in found]


async def run(index=None, *, now: datetime | None = None) -> dict:
    """Look at every saved search whose alert is on, and send what is new."""
    from filearr.alerts.ops import emit_saved_search

    now = now or datetime.now(UTC)
    out = {"searches": 0, "alerts": 0}
    async with db.SessionLocal() as session:
        ids = (
            await session.execute(
                select(SavedSearch.id).where(SavedSearch.alert_params.is_not(None))
            )
        ).scalars().all()
    if not ids:
        return out
    if index is None:
        from filearr.config import get_settings
        from filearr.search import client

        async with client() as c:
            return await run(c.index(get_settings().meili_index), now=now)
    for search_id in ids:
        out["searches"] += 1
        async with db.SessionLocal() as session:
            row = await session.get(SavedSearch, search_id)
            if row is None or row.alert_params is None or row.alert_through is None:
                continue
            start, name = row.alert_through, row.name
            try:
                compiled = compile_search(row.alert_params)
                end = await _window_end(session, start, now)
                if end <= start:
                    continue
                names: list[str] = []
                async for files in _new_files(session, start, end):
                    names += await _matches(index, compiled, files)
            except Exception as exc:  # noqa: BLE001 - the next run looks again
                log.warning("alert for saved search %r could not run: %s", name, exc)
                await session.rollback()
                continue
            row.alert_through = end
            await session.commit()
            if names and await emit_saved_search(
                session, search_id=search_id, name=name, files=names, run_key=end.isoformat(),
                now=now,
            ):
                out["alerts"] += 1
    return out

"""Gaps in numbered media: missing TV episodes and missing album tracks.

Both reports read the numbers in file names (``S01E05``, ``1x05``, ``07 - Song``), not the
extracted metadata: a double episode (``S01E01-E02``) has no episode number there, and
track numbers are not extracted at all. A gap is a number below the highest one present,
so an episode or track missing at the very end cannot be seen.

The access limit of the caller goes into the innermost select: a file they may not see
must neither count as present nor name a folder.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import Integer, Text, and_, case, cast, func, literal, or_, select
from sqlalchemy.dialects.postgresql import ARRAY

from filearr.models import Item, ItemStatus, Library

#: ``S01E05``, ``s01.e05``, ``S01E05E06``, ``S01E05-E06``, ``S01E05-06`` (not ``S01E05-720p``).
_SXXEYY = (
    r"(?i)(?:^|[^a-z0-9])s(\d{1,4})[ ._-]*e(\d{1,4})(?:[ ._-]*e(\d{1,4}))*"
    r"(?:-(\d{2,3})(?![\dpi]))?"
)
#: ``1x05`` (not ``1920x1080``).
_NXNN = r"(?:^|[^0-9])(\d{1,2})x(\d{2,3})(?![0-9])"
#: A folder that holds one episode, and one that holds a season: the show is above it.
_EPISODE_DIR = r"(?i)(?:^|/)[^/]*s\d{1,4}[ ._-]*e\d{1,4}[^/]*$"
_SEASON_DIR = r"(?i)(?:^|/)(?:(?:season|series|staffel|saison|s)[ ._-]*\d+[^/]*|specials?)$"
#: A double episode covers a few numbers; a larger step is a misread name.
_MAX_SPAN = 20
#: Seasons numbered by year have no "missing" years.
_YEAR_SEASON = 1900

#: ``07 Song``, ``07. Song``, ``1-07 Song`` (disc 1); else the last `` - 07 - `` in the name.
_TRACK = r"^(?:(\d{1,2})-)?(\d{1,3})(?![0-9])[ ._-]"
_TRACK_INSIDE = r"^\D.* - (\d{2,3}) - "
#: A folder counts as an album from this many numbered files and this share of them.
_MIN_TRACKS = 3
_NUMBERED_SHARE = 0.8


def ranges(numbers: list[int]) -> str:
    """``[3, 4, 7]`` -> ``"3-4, 7"`` (sorted, distinct input)."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


def _absent(first: int, last: int, present: list[int]) -> list[int]:
    have = set(present)
    return [n for n in range(first, last + 1) if n not in have]


def _int(value):
    return cast(value, Integer)


def _match(pattern: str):
    """The groups of ``pattern`` in the file name, or NULL."""
    return func.regexp_match(Item.filename, pattern, type_=ARRAY(Text))


def _files(params, scope_clause, *columns, where):
    stmt = (
        select(
            Item.library_id,
            Library.name.label("library"),
            func.regexp_replace(Item.rel_path, "/?[^/]*$", "").label("dir"),
            Item.filename,
            *columns,
        )
        .join(Library, Library.id == Item.library_id)
        .where(Item.status == ItemStatus.active, Item.sidecar_of.is_(None), *where)
    )
    if params.library_id is not None:
        stmt = stmt.where(Item.library_id == params.library_id)
    if scope_clause is not None:
        stmt = stmt.where(scope_clause)
    # Materialized: each regular expression runs once per file.
    return stmt.cte("files").prefix_with("MATERIALIZED")


def episodes(params, scope_clause=None):
    f = _files(
        params, scope_clause,
        _match(_SXXEYY).label("a"),
        _match(_NXNN).label("b"),
        where=(Item.file_category == "video", Item.file_group.is_distinct_from("subtitle")),
    )
    first = _int(func.coalesce(f.c.a[2], f.c.b[2]))
    last = func.greatest(first, _int(f.c.a[3]), _int(f.c.a[4]))
    folder = func.regexp_replace(func.regexp_replace(f.c.dir, _EPISODE_DIR, ""), _SEASON_DIR, "")
    # Files that lie loose at the top: the show is what stands before the number.
    prefix = func.btrim(func.regexp_replace(f.c.filename, _SXXEYY + ".*$", ""), " ._-")
    e = (
        select(
            f.c.library_id, f.c.library,
            func.coalesce(func.nullif(folder, ""), prefix).label("show"),
            func.nullif(folder, "").label("folder"),
            _int(func.coalesce(f.c.a[1], f.c.b[1])).label("season"),
            first.label("first"),
            case((last - first <= _MAX_SPAN, last), else_=first).label("last"),
        )
        .where(or_(f.c.a.isnot(None), f.c.b.isnot(None)))
        .subquery("e")
    )
    series = func.generate_series(e.c.first, e.c.last)
    n = series.table_valued("n", name="n").render_derived().lateral()
    seasons = (
        select(
            e.c.library_id,
            func.min(e.c.library).label("library"),
            func.lower(e.c.show).label("show_key"),
            func.min(e.c.show).label("show"),
            func.min(e.c.folder).label("folder"),
            e.c.season,
            func.array_agg(n.c.n.distinct()).label("present"),
            func.count(n.c.n.distinct()).label("have"),
            func.min(n.c.n).label("lowest"),
            func.max(n.c.n).label("highest"),
        )
        .select_from(e.join(n, literal(True)))
        .where(e.c.season > 0, n.c.n > 0)
        .group_by(e.c.library_id, func.lower(e.c.show), e.c.season)
        .subquery("seasons")
    )
    by_show = {"partition_by": (seasons.c.library_id, seasons.c.show_key),
               "order_by": seasons.c.season}
    r = select(
        seasons,
        func.coalesce(func.lag(seasons.c.season).over(**by_show), 0).label("before"),
        func.lag(seasons.c.highest).over(**by_show).label("before_highest"),
    ).subquery("r")
    # A season that starts above the previous one's end goes on counting from there.
    start = case((r.c.lowest > r.c.before_highest, r.c.lowest), else_=1)
    return (
        select(r, start.label("start"))
        .where(
            or_(
                r.c.highest - start + 1 > r.c.have,
                and_(r.c.season - r.c.before > 1, r.c.season < _YEAR_SEASON),
            )
        )
        .order_by(r.c.library, r.c.show_key, r.c.season)
    )


def episode_row(r: Any) -> dict:
    missing = _absent(r.start, r.highest, r.present)
    seasons = range(r.before + 1, r.season) if r.season < _YEAR_SEASON else []
    return {
        "library_id": str(r.library_id),
        "library": r.library,
        "folder": r.folder or "/",
        "show": r.show,
        "season": r.season,
        "have": r.have,
        "highest": r.highest,
        "missing_count": len(missing),
        "missing": ranges(missing),
        "missing_seasons": ranges(list(seasons)),
    }


def tracks(params, scope_clause=None):
    f = _files(
        params, scope_clause,
        _match(_TRACK).label("a"),
        _match(_TRACK_INSIDE).label("b"),
        where=(
            Item.file_category == "audio",
            Item.file_group.in_(("audio-lossy", "audio-lossless")),
        ),
    )
    folder = {"partition_by": (f.c.library_id, f.c.dir)}
    number = _int(func.coalesce(f.c.a[2], f.c.b[1]))
    t = select(
        f.c.library_id, f.c.library, f.c.dir,
        func.coalesce(_int(f.c.a[1]), 1).label("disc"),
        number.label("n"),
        (func.count(number).over(**folder) >= _NUMBERED_SHARE * func.count().over(**folder))
        .label("numbered"),
    ).subquery("t")
    have = func.count(t.c.n.distinct())
    highest = func.max(t.c.n)
    return (
        select(
            t.c.library_id,
            func.min(t.c.library).label("library"),
            t.c.dir.label("album"),
            t.c.disc,
            func.array_agg(t.c.n.distinct()).label("present"),
            have.label("have"),
            highest.label("highest"),
        )
        .where(t.c.numbered, t.c.n > 0, t.c.dir != "")
        .group_by(t.c.library_id, t.c.dir, t.c.disc)
        # With more gaps than files the numbers are not a track list.
        .having(have >= _MIN_TRACKS, highest > have, highest - have <= have)
        .order_by(func.min(t.c.library), t.c.dir, t.c.disc)
    )


def track_row(r: Any) -> dict:
    missing = _absent(1, r.highest, r.present)
    return {
        "library_id": str(r.library_id),
        "library": r.library,
        "folder": r.album,
        "album": r.album,
        "disc": r.disc,
        "have": r.have,
        "highest": r.highest,
        "missing_count": len(missing),
        "missing": ranges(missing),
    }

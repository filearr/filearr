"""Three clean-up reports: files that vanished, films kept more than once, and folders
where only the companion files of deleted media are left.

As in :mod:`filearr.gaps`, the caller's access limit goes into every innermost select: a
file they may not see is neither listed nor counted as a copy.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import (
    Integer,
    Text,
    and_,
    case,
    cast,
    distinct,
    false,
    func,
    literal,
    literal_column,
    not_,
    or_,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by
from sqlalchemy.orm import aliased

from filearr.folder_copies import TRUSTED
from filearr.models import Item, ItemStatus, Library

_FOLDER = func.regexp_replace(Item.rel_path, "/?[^/]*$", "")


def _limited(stmt, params, scope_clause):
    if params.library_id is not None:
        stmt = stmt.where(Item.library_id == params.library_id)
    if scope_clause is not None:
        stmt = stmt.where(scope_clause)
    return stmt


# --------------------------------------------------------------------------- #
# Vanished files                                                              #
# --------------------------------------------------------------------------- #
def _place(item, library):
    """Where a file is on its machine; the case of names is ignored for agents."""
    root = func.rtrim(func.replace(library.root_path, "\\", "/"), "/")
    place = root.op("||")("/").op("||")(item.rel_path)
    return case((library.source_agent_id.is_not(None), func.lower(place)), else_=place)


def vanished(params, scope_clause=None):
    gone = _limited(
        select(
            Item.library_id, Library.name.label("library"), _FOLDER.label("folder"),
            Item.filename, Item.size, Item.last_seen, Item.path, Library.source_agent_id,
            Item.quick_hash, Item.mid_hash, Item.content_hash, Item.inode,
            _place(Item, Library).label("place"),
        )
        .join(Library, Library.id == Item.library_id)
        .where(Item.status == ItemStatus.missing, Item.sidecar_of.is_(None)),
        params, scope_clause,
    ).cte("gone").prefix_with("MATERIALIZED")
    # Samples prove nothing once two files with the same ones are known to differ.
    same = aliased(Item)
    told_apart = (
        select(func.min(same.content_hash) != func.max(same.content_hash))
        .where(
            same.quick_hash == gone.c.quick_hash,
            same.size == gone.c.size,
            same.mid_hash.is_not_distinct_from(gone.c.mid_hash),
        )
        .scalar_subquery()
    )
    # The copy may be in any library that is known to be there (folder_copies.TRUSTED).
    trusted = text(f"SELECT id FROM ({TRUSTED}) trusted").columns(Library.id).subquery("ok")
    home = aliased(Library)
    copy = (
        select(Item.id)
        .join(home, home.id == Item.library_id)
        .where(
            Item.status == ItemStatus.active,
            Item.library_id.in_(select(trusted.c.id)),
            Item.quick_hash == gone.c.quick_hash,
            Item.size == gone.c.size,
            # The same file, listed by another library that has not been scanned since.
            or_(
                and_(Item.path != gone.c.path, _place(Item, home) != gone.c.place),
                home.source_agent_id.is_distinct_from(gone.c.source_agent_id),
            ),
            # Or listed under another name.
            func.coalesce(Item.inode != gone.c.inode, True),
            Item.symlink_target.is_(None),
            case(
                (and_(Item.content_hash.is_not(None), gone.c.content_hash.is_not(None)),
                 Item.content_hash == gone.c.content_hash),
                else_=and_(
                    Item.mid_hash.is_not_distinct_from(gone.c.mid_hash),
                    or_(Item.mid_hash.is_not(None), Item.size <= 128 * 1024),
                    not_(func.coalesce(told_apart, False)),
                ),
            ),
        )
    )
    if scope_clause is not None:
        copy = copy.where(scope_clause)
    f = select(gone, and_(gone.c.size > 0, copy.exists()).label("copied")).subquery("f")
    lost = func.coalesce(func.sum(f.c.size).filter(not_(f.c.copied)), 0)
    return (
        select(
            f.c.library_id,
            func.min(f.c.library).label("library"),
            f.c.folder,
            func.count().label("files"),
            func.count().filter(f.c.copied).label("copied"),
            func.sum(f.c.size).label("bytes"),
            lost.label("lost"),
            func.max(f.c.last_seen).label("last_seen"),
            func.min(f.c.filename).label("example"),
        )
        .group_by(f.c.library_id, f.c.folder)
        .order_by(lost.desc(), func.count().desc(), func.min(f.c.library), f.c.folder)
    )


def vanished_row(r: Any) -> dict:
    return {
        "library_id": str(r.library_id),
        "library": r.library,
        "folder": r.folder or "/",
        "missing_files": r.files,
        "copy_elsewhere": r.copied,
        "no_copy": r.files - r.copied,
        "size": int(r.bytes or 0),
        "size_without_copy": int(r.lost),
        "last_seen": r.last_seen.isoformat() if r.last_seen else "",
        "example": r.example,
    }


# --------------------------------------------------------------------------- #
# Films kept more than once                                                   #
# --------------------------------------------------------------------------- #
#: An episode, by its name: a series has one title and year for all its files.
_EPISODE = r"(^|[^a-z0-9])(s\d{1,4}[ ._-]*e\d{1,4}|\d{1,2}x\d{2,3})([^0-9]|$)"
#: One film in several files, at the end of the name: "Film (1980) cd1.avi".
_PART = r"[ ._-](cd|dis[ck]|pt|part)[ ._-]?\d{1,2}\.[^.]*$"
_EXTRA = r"(trailer|sample|featurette|behindthescenes|deleted|interview|scene|short|other)"
_EXTRA_NAME = rf"[ ._-]{_EXTRA}\d*\.[^.]*$"
#: Folders of extras, and the inside of a disc, where every chapter is a file.
_EXTRA_DIR = (
    r"(^|/)(extras?|featurettes?|trailers?|samples?|behind the scenes|deleted scenes|interviews"
    r"|scenes|shorts|other|specials?|season[ ._-]*\d+|bdmv|video_ts|stream)/"
)
_MIN_SECONDS = 20 * 60


def films(params, scope_clause=None):
    name, path = func.lower(Item.filename), func.lower(Item.rel_path)
    # An edited title or year counts, as everywhere else.
    title = func.coalesce(func.nullif(Item.user_metadata["title"].as_string(), ""), Item.title)
    own_year = Item.user_metadata["year"].as_string()
    year = case((own_year.op("~")(r"^\d{4}$"), cast(own_year, Integer)), else_=Item.year)
    bare_title = func.regexp_replace(func.lower(title), r"^(the|a|an) ", "")
    seconds = Item.metadata_["duration"].as_float()
    f = _limited(
        select(
            Item.id, Library.name.label("library"), Item.rel_path, Item.size,
            title.label("title"), year.label("year"), seconds.label("seconds"),
            Item.metadata_["width"].as_float().label("width"),
            Item.metadata_["height"].as_float().label("height"),
            Item.metadata_["video_codec"].as_string().label("codec"),
            func.regexp_replace(bare_title, r"[^[:alnum:]]+", "", "g").label("key"),
            Item.external_ids["imdb"].as_string().label("imdb"),
            Item.external_ids["tmdb"].as_string().label("tmdb"),
            Item.quick_hash, Item.mid_hash, Item.content_hash,
            # Hard links are one file under two names.
            func.row_number().over(
                partition_by=(
                    # The numbers mean nothing on another machine.
                    Item.source_agent_id, Item.dev, Item.inode,
                    # Without an inode every row is its own file.
                    func.coalesce(cast(Item.inode, Text), cast(Item.id, Text)),
                ),
                order_by=(Item.rel_path, Item.id),
            ).label("link"),
        )
        .join(Library, Library.id == Item.library_id)
        .where(
            Item.status == ItemStatus.active,
            Item.file_category == "video",
            Item.file_group.is_distinct_from("subtitle"),
            Item.sidecar_of.is_(None),
            Item.symlink_target.is_(None),
            title.is_not(None),
            year.is_not(None),
            Item.metadata_["season"].as_string().is_(None),
            not_(name.op("~")(_EPISODE)),
            not_(name.op("~")(_PART)),
            not_(name.op("~")(_EXTRA_NAME)),
            not_(path.op("~")(_EXTRA_DIR)),
            or_(seconds.is_(None), seconds >= _MIN_SECONDS),
        ),
        params, scope_clause,
    ).subquery("f")
    group = {"partition_by": (f.c.key, f.c.year)}

    def differs(column):
        # count(DISTINCT) is not allowed in a window.
        return func.coalesce(func.min(column).over(**group) != func.max(column).over(**group),
                             False)

    g = select(
        f,
        func.count().over(**group).label("copies"),
        func.sum(f.c.size).over(**group).label("total"),
        func.max(f.c.size).over(**group).label("largest"),
        # Identical files are in the duplicate reports. NULLs do not count as different.
        or_(*(differs(c) for c in (f.c.size, f.c.quick_hash, f.c.mid_hash, f.c.content_hash)))
        .label("differ"),
        # Two films can share a title and a year.
        or_(differs(f.c.imdb), differs(f.c.tmdb)).label("other_film"),
    ).where(f.c.link == 1, f.c.key != "").subquery("g")
    return (
        select(g)
        .where(g.c.copies > 1, g.c.differ, not_(g.c.other_film))
        .order_by(
            (g.c.total - g.c.largest).desc(), g.c.key, g.c.year,
            func.coalesce(g.c.height, 0).desc(), g.c.size.desc(), g.c.id,
        )
    )


def film_row(r: Any) -> dict:
    return {
        "film": f"{r.title} ({r.year})",
        "film_key": f"{r.key} {r.year}",
        "copies": r.copies,
        "total": int(r.total or 0),
        "library": r.library,
        "rel_path": r.rel_path,
        "resolution": f"{r.width:.0f}x{r.height:.0f}" if r.width and r.height else "",
        "codec": r.codec or "",
        "minutes": round(r.seconds / 60) if r.seconds else "",
        "size": int(r.size or 0),
        "item_id": str(r.id),
    }


# --------------------------------------------------------------------------- #
# Audio in another language                                                   #
# --------------------------------------------------------------------------- #
#: Trailers and other extras; not seasons, as in ``_EXTRA_DIR``.
_BONUS_DIR = (
    r"(^|/)(extras?|featurettes?|trailers?|samples?|behind the scenes|deleted scenes"
    r"|interviews|scenes|shorts)/"
)
#: Not labelled, several, uncoded, no words, private codes: says nothing about the language.
_UNKNOWN_LANGUAGE = r"(^|\+)(und|unk|mul|mis|zxx|q[a-t][a-z])(\+|-|$)"


def _wanted_languages() -> str:
    """A pattern for a list like "eng+jpn" that has one of the wanted languages."""
    from filearr.config import get_settings

    codes = [c.strip().lower() for c in get_settings().audio_languages.split(",")]
    codes = [c for c in codes if re.fullmatch("[a-z]{2,3}", c)] or ["eng", "en"]
    return rf"(^|\+)({'|'.join(codes)})(\+|-|$)"


def _languages(kind: str):
    """The languages of a file's tracks, "eng+jpn"; NULL without tracks."""
    tracks = Item.metadata_[kind]
    is_list = func.jsonb_typeof(tracks) == "array"
    track = func.jsonb_array_elements(case((is_list, tracks), else_=text("'[]'::jsonb")))
    track = track.table_valued("value", name="track", joins_implicitly=True).c.value
    language = func.lower(func.coalesce(track.op("->>")("language"), "und"))
    return (
        select(func.string_agg(distinct(language), aggregate_order_by(literal_column("'+'"),
                                                                      language)))
        .where(func.coalesce(track.op("->>")("title"), "").op("!~*")("commentary"))
        .correlate(Item)
        .scalar_subquery()
    )


def foreign_audio(params, scope_clause=None):
    wanted = _wanted_languages()
    name, path = func.lower(Item.filename), func.lower(Item.rel_path)
    f = _limited(
        select(
            Item.library_id, Library.name.label("library"), _FOLDER.label("folder"),
            Item.filename, Item.size, _languages("audio_tracks").label("audio"),
            _languages("subtitle_tracks").label("subtitles"),
        )
        .join(Library, Library.id == Item.library_id)
        .where(
            Item.status == ItemStatus.active,
            Item.file_category == "video",
            Item.sidecar_of.is_(None),
            Item.symlink_target.is_(None),
            not_(name.op("~")(_EXTRA_NAME)),
            not_(path.op("~")(_BONUS_DIR)),
        ),
        params, scope_clause,
    ).cte("f").prefix_with("MATERIALIZED")
    size = func.sum(f.c.size)
    return (
        select(
            f.c.library_id,
            func.min(f.c.library).label("library"),
            f.c.folder,
            func.count().label("files"),
            func.string_agg(distinct(f.c.audio), literal_column("', '")).label("audio"),
            func.count().filter(f.c.subtitles.op("~")(wanted)).label("with_subtitles"),
            size.label("bytes"),
            func.min(f.c.filename).label("example"),
        )
        .where(
            f.c.audio.is_not(None),
            not_(f.c.audio.op("~")(wanted)),
            not_(f.c.audio.op("~")(_UNKNOWN_LANGUAGE)),
        )
        .group_by(f.c.library_id, f.c.folder)
        .order_by(size.desc(), func.min(f.c.library), f.c.folder)
    )


def foreign_audio_row(r: Any) -> dict:
    return {
        "library_id": str(r.library_id),
        "library": r.library,
        "folder": r.folder or "/",
        "files": r.files,
        "audio": r.audio,
        "with_subtitles": r.with_subtitles,
        "size": int(r.bytes or 0),
        "example": r.example,
    }


# --------------------------------------------------------------------------- #
# Leftover folders                                                            #
# --------------------------------------------------------------------------- #
#: Folders that hold only pictures or subtitles by design.
_ART_DIR = (
    r"(^|/)(subs|subtitles|art|artwork|scans|covers?|extrafanart|extrathumbs|metadata"
    r"|\.actors)$"
)


def leftovers(params, scope_clause=None):
    from filearr.reports import _sidecar_shape_predicate

    companion = func.coalesce(
        or_(_sidecar_shape_predicate(), Item.file_group == "subtitle"), False
    )
    named = func.coalesce(
        or_(
            Item.extension == "nfo", Item.file_group == "subtitle",
            func.lower(Item.filename).like("%\\_jrsidecar.xml", escape="\\"),
        ),
        False,
    )
    d = _limited(
        select(
            Item.library_id, Library.name.label("library"), _FOLDER.label("folder"),
            func.count().label("files"),
            func.sum(Item.size).label("bytes"),
            func.bool_or(not_(companion)).label("media"),
            # A lone picture named "cover.jpg" can be anything.
            func.bool_or(named).label("named"),
        )
        .join(Library, Library.id == Item.library_id)
        .where(
            Item.status == ItemStatus.active,
            # With a filter the media may be there but not listed here.
            *(
                func.cardinality(c) == 0
                for c in (Library.enabled_categories, Library.enabled_groups,
                          Library.include_globs, Library.exclude_globs)
            ),
        )
        .group_by(Item.library_id, Library.name, _FOLDER),
        params, scope_clause,
    ).subquery("d")
    # Every folder with all that is below it.
    parts = func.string_to_array(d.c.folder, "/", type_=ARRAY(Text))
    depth = func.cardinality(parts)
    series = func.generate_series(1, depth).table_valued("n", name="n")
    n = series.render_derived().lateral()
    folder = func.array_to_string(parts[1 : n.c.n], "/")
    tree = (
        select(
            d.c.library_id, d.c.library, folder.label("folder"),
            func.sum(d.c.files).label("files"),
            func.sum(d.c.bytes).label("bytes"),
            func.bool_or(d.c.media).label("media"),
            func.bool_or(d.c.named).label("named"),
            func.bool_or(and_(d.c.media, n.c.n == depth)).label("media_in_it"),
        )
        .select_from(d.join(n, literal(True)))
        .group_by(d.c.library_id, d.c.library, folder)
        .cte("tree")
        .prefix_with("MATERIALIZED")
    )
    above = tree.alias("above")
    stmt = (
        select(tree.c.library_id, tree.c.library, tree.c.folder, tree.c.files, tree.c.bytes)
        .outerjoin(
            above,
            and_(
                above.c.library_id == tree.c.library_id,
                above.c.folder == func.regexp_replace(tree.c.folder, "/[^/]*$", ""),
                above.c.folder != tree.c.folder,
            ),
        )
        .where(
            not_(tree.c.media),
            tree.c.named,
            # Only the topmost: the folder above it has media somewhere, or is the library.
            func.coalesce(above.c.media, True),
            # "Film/Subs" belongs to the film in "Film".
            not_(func.coalesce(above.c.media_in_it, False)),
            not_(func.lower(tree.c.folder).op("~")(_ART_DIR)),
        )
        .order_by(tree.c.library, tree.c.folder)
    )
    # Who cannot see a folder's media must not be told that there is none.
    return stmt if scope_clause is None else stmt.where(false())


def leftover_row(r: Any) -> dict:
    return {
        "library_id": str(r.library_id), "library": r.library, "folder": r.folder,
        "files": int(r.files), "size": int(r.bytes or 0),
    }

"""Copied folders: folders whose files all exist somewhere else too.

A nightly run compares the stored checksums of all files and keeps the folders that could
be deleted, *all of them together*, with a copy of every compared file still left. Postgres
does the comparing; no file is read.

For one set of identical files, the folders that hold *every* copy are the deepest folder
above all of them (``fc_only`` below) and the folders above that one. So a folder is copied
elsewhere when no such deepest folder lies in it. That needs one pass, not a comparison of
folders with each other. Of folders that are copies of each other, :func:`choose` then
leaves one out.

People delete files because of this, so whatever is in doubt counts as "no copy":

- Files with a full checksum are equal when it is. Without one, samples of the file are
  compared, and only while no two files with these samples are known to differ.
- A library that is switched off, whose last scan failed or whose agent is silent proves
  nothing: its disk may be gone.
- One file listed by two libraries, or under two names (hard links, a folder mounted twice),
  is not a copy of itself. Equal contents with one inode number are taken for one file,
  whatever the device number: that differs when a share is mounted twice. An agent
  reports it (not on Windows) with each new or changed file; until then its links go unnoticed.
- A folder also holds what only another library lists in it, one that lies inside this one
  or around it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import false, func, select, text
from sqlalchemy.orm import aliased

from filearr import db
from filearr.models import FolderCopy, Library

log = logging.getLogger("filearr.folder_copies")

#: Where the copies are is worked out from files with at most this many copies: an icon
#: that exists a thousand times says nothing and costs a million comparisons.
MAX_COPIES = 20
MIN_FILES = 2
#: quick_hash covers a file up to this size completely.
_SMALL = 2 * 64 * 1024

#: Every library with the machine it is on, its root folder (in lower case where names
#: differing in case are the same: ``fold``), and whether its files are there as far as
#: anyone knows (``ok``).
_LIBRARIES = """
    SELECT l.id, coalesce(l.source_agent_id::text, '') AS host, n.fold,
           CASE WHEN n.fold THEN lower(n.root) ELSE n.root END AS root,
           coalesce(l.enabled AND CASE WHEN l.source_agent_id IS NOT NULL
               THEN g.last_seen_at > now() - interval '7 days' AND g.revoked_at IS NULL
               ELSE (SELECT r.status FROM scan_runs r
                     WHERE r.library_id = l.id AND r.rel_path IS NULL
                       AND r.status NOT IN ('running', 'stopping')
                     ORDER BY r.started_at DESC LIMIT 1) IS DISTINCT FROM 'failed' END,
               false) AS ok
    FROM libraries l LEFT JOIN agents g ON g.id = l.source_agent_id
    CROSS JOIN LATERAL (
        SELECT rtrim(replace(l.root_path, chr(92), '/'), '/') || '/' AS root,
               coalesce(g.platform <> 'linux', false) AS fold) n
"""
#: The libraries that count as a place where a copy is.
TRUSTED = f"SELECT id FROM ({_LIBRARIES}) every WHERE ok"
#: Where item ``i`` of library ``l`` is on its machine. ``items.path`` does not say it for
#: agents: they store the relative path there.
_PLACE = "(l.root || CASE WHEN l.fold THEN lower(i.rel_path) ELSE i.rel_path END)"

#: A file that can be compared: with a full checksum, or with all samples it should have.
_COMPARABLE = f"""(quick_hash IS NOT NULL AND symlink_target IS NULL AND
    (content_hash IS NOT NULL OR mid_hash IS NOT NULL OR size <= {_SMALL}))"""

#: Two files are equal when they have the same key. ``lo`` and ``hi`` are the lowest and the
#: highest full checksum among all files with the same samples: NULL when there is none,
#: different when the samples cannot tell the files apart.
_KEY = """CASE WHEN content_hash IS NOT NULL THEN size || ':' || content_hash
    WHEN lo IS NULL THEN size || '~' || quick_hash || ':' || coalesce(mid_hash, '')
    WHEN lo = hi THEN size || ':' || lo
    ELSE '?' || id END"""
_SAMPLES = "(PARTITION BY size, quick_hash, mid_hash)"

# ``dir`` is '<library id>/<folder>/': one tree over all libraries. It ends in '/', so
# that sorting by bytes (COLLATE "C") keeps a folder's contents together: "a/b-x/" is
# not between "a/b/" and "a/b/c/".
_DIR = """(coalesce(e.top, i.library_id) || '/' ||
           regexp_replace(coalesce(e.rel, i.rel_path), '[^/]*$', '')) COLLATE "C\""""
_ABOVE = """CROSS JOIN LATERAL (
        SELECT (array_to_string(p[1:n], '/') || '/') COLLATE "C" AS dir
        FROM (SELECT string_to_array(rtrim(d.dir, '/'), '/') AS p) s,
             generate_series(1, cardinality(p)) n
    ) a"""

_FIND = (
    "SET LOCAL work_mem = '128MB'",
    # Of libraries inside each other, ``main`` is the outer one: folders are listed there.
    # The others are with the main library that they share a part of the disk with.
    f"""
    CREATE TEMP TABLE fc_library ON COMMIT DROP AS
    WITH every AS MATERIALIZED ({_LIBRARIES}), main AS (
        SELECT * FROM every t WHERE ok AND NOT EXISTS (
            SELECT 1 FROM every o WHERE o.ok AND o.id <> t.id AND o.host = t.host
              AND starts_with(t.root, o.root) AND (o.root <> t.root OR o.id < t.id)))
    SELECT l.*, l.id = m.id AS main, m.id AS top, m.root AS top_root
    FROM every l JOIN main m ON m.host = l.host
     AND (starts_with(l.root, m.root) OR starts_with(m.root, l.root))
    """,
    # What those others list in the main library's folders and it does not. Not ``sure``:
    # the main library says that the file is gone, or the other library may be out of date.
    f"""
    CREATE TEMP TABLE fc_extra ON COMMIT DROP AS
    SELECT i.id, l.top, r.rel, l.ok AND o.id IS NULL AS sure
    FROM fc_library l JOIN items i ON i.library_id = l.id
    CROSS JOIN LATERAL (
        SELECT substr(l.root || i.rel_path, length(l.top_root) + 1) AS rel) r
    LEFT JOIN items o ON o.library_id = l.top AND o.rel_path = r.rel
    WHERE NOT l.main AND i.status = 'active' AND i.size > 0
      AND starts_with({_PLACE}, l.top_root) AND (o.id IS NULL OR o.status <> 'active')
    """,
    "ANALYZE fc_extra",
    f"""
    CREATE TEMP TABLE fc_file ON COMMIT DROP AS
    WITH known AS (
        SELECT id, library_id, rel_path, path, size, quick_hash, mid_hash, content_hash, inode,
               status = 'active' AS active,
               min(content_hash) OVER w AS lo, max(content_hash) OVER w AS hi
        FROM items WHERE size > 0 AND {_COMPARABLE} WINDOW w AS {_SAMPLES}
    )
    SELECT {_DIR} AS dir, regexp_replace(i.rel_path, '^.*/', '') AS name, i.size,
           i.content_hash IS NOT NULL AS read_in_full, i.key, i.inode,
           hashtextextended(
               l.host || ':' || CASE WHEN l.host = '' THEN i.path ELSE {_PLACE} END, 0) AS place
    FROM (SELECT *, {_KEY} AS key FROM known WHERE active) i
    LEFT JOIN fc_extra e ON e.id = i.id AND e.sure
    JOIN fc_library l ON l.id = i.library_id AND (l.main OR l.top = e.top)
    """,
    """
    CREATE TEMP TABLE fc_key ON COMMIT DROP AS
    SELECT row_number() OVER ()::int AS no, key, count(*) AS copies,
           min(dir) AS low, max(dir) AS high, bool_and(read_in_full) AS read_in_full,
           count(inode) > count(DISTINCT inode) OR count(*) > count(DISTINCT place) AS linked
    FROM fc_file GROUP BY key
    """,
    "ANALYZE fc_file",
    "ANALYZE fc_key",
    # The deepest folder with all copies: what the first and the last path have in common.
    """
    CREATE TEMP TABLE fc_only ON COMMIT DROP AS
    SELECT CASE WHEN low = high THEN low ELSE (
               SELECT coalesce(string_agg(l.part || '/', '' ORDER BY l.n), '')
               FROM (
                   SELECT a.part, a.n, bool_and(a.part = b.part) OVER (ORDER BY a.n) AS same
                   FROM unnest(string_to_array(rtrim(low, '/'), '/')) WITH ORDINALITY a(part, n)
                   JOIN unnest(string_to_array(rtrim(high, '/'), '/')) WITH ORDINALITY b(part, n)
                     USING (n)
               ) l WHERE l.same
           ) END COLLATE "C" AS dir,
           sum(copies) AS files
    FROM fc_key WHERE NOT linked GROUP BY 1
    """,
    f"""
    CREATE TEMP TABLE fc_direct ON COMMIT DROP AS
    SELECT dir, sum(files) AS files, sum(bytes) AS bytes, sum(only_here) AS only_here,
           sum(not_compared) AS not_compared, bool_and(read_in_full) AS read_in_full
    FROM (
        SELECT f.dir, count(*) AS files, sum(f.size) AS bytes,
               count(*) FILTER (WHERE k.linked) AS only_here, 0 AS not_compared,
               bool_and(k.read_in_full) AS read_in_full
        FROM fc_file f JOIN fc_key k USING (key) GROUP BY f.dir
        UNION ALL
        SELECT dir, 0, 0, files, 0, true FROM fc_only WHERE dir <> ''
        UNION ALL
        SELECT {_DIR}, 0, 0, 0, count(*), true
        FROM items i LEFT JOIN fc_extra e ON e.id = i.id
        WHERE status = 'active' AND size > 0 AND (NOT {_COMPARABLE} OR NOT e.sure)
          AND (e.id IS NOT NULL OR library_id IN (SELECT id FROM fc_library WHERE main))
        GROUP BY 1
    ) x GROUP BY dir
    """,
    "ANALYZE fc_direct",
    # Every folder with all that is below it.
    f"""
    CREATE TEMP TABLE fc_tree ON COMMIT DROP AS
    SELECT a.dir, sum(files) AS files, sum(bytes) AS bytes,
           sum(only_here) AS only_here, sum(not_compared) AS not_compared,
           bool_and(read_in_full) AS read_in_full
    FROM fc_direct d {_ABOVE}
    GROUP BY a.dir
    """,
    "ANALYZE fc_tree",
    # Only the topmost: with a folder, everything in it is copied as well. A folder of
    # mostly unknown contents does not count; its subfolders may.
    """
    CREATE TEMP TABLE fc_top ON COMMIT DROP AS
    SELECT row_number() OVER ()::int AS no, t.* FROM fc_tree t
    LEFT JOIN fc_tree p ON p.dir = regexp_replace(t.dir, '[^/]*/$', '')
    WHERE t.only_here = 0 AND t.files >= :min_files AND t.not_compared <= t.files
      AND coalesce(p.only_here > 0 OR p.not_compared > p.files, true)
    """,
    "ANALYZE fc_top",
    f"""
    CREATE TEMP TABLE fc_in ON COMMIT DROP AS
    SELECT d.dir, top.dir AS top, top.no
    FROM (SELECT DISTINCT dir FROM fc_file) d {_ABOVE}
    JOIN fc_top top ON top.dir = a.dir
    """,
    "ANALYZE fc_in",
)

#: How often each file is in each of these folders, and how many copies it has at all.
_COUNTS = """
    SELECT i.no, k.no, count(*)::int, k.copies::int
    FROM fc_in i JOIN fc_file f USING (dir) JOIN fc_key k USING (key)
    GROUP BY i.no, k.no, k.copies
"""

_STORE = (
    "DELETE FROM fc_top WHERE no <> ALL(:chosen)",
    "DELETE FROM fc_in WHERE no <> ALL(:chosen)",
    "ANALYZE fc_in",
    "DELETE FROM folder_copies",
    """
    WITH inside AS (
        SELECT f.key, i.top, substr(f.dir, length(i.top) + 1) || f.name AS rest
        FROM fc_in i JOIN fc_file f USING (dir) JOIN fc_key k USING (key)
        WHERE k.copies <= :max_copies
    ), place AS (
        SELECT i.top, i.rest,
               -- The same place below another folder, or else just its folder.
               CASE WHEN right(o.dir || o.name, length(i.rest) + 1) = '/' || i.rest
                    THEN left(o.dir || o.name, -length(i.rest))
                    ELSE o.dir END AS base
        FROM inside i JOIN fc_file o USING (key)
        -- Only copies that stay when all listed folders go.
        WHERE NOT EXISTS (SELECT 1 FROM fc_in g WHERE g.dir = o.dir)
    ), best AS (
        SELECT DISTINCT ON (top) top, base, files FROM (
            SELECT top, base, count(DISTINCT rest) AS files FROM place GROUP BY top, base
        ) y ORDER BY top, files DESC, length(base), base
    )
    INSERT INTO folder_copies (library_id, folder, files, bytes, not_compared, read_in_full,
                               copy_library_id, copy_folder, copy_files, checked_at)
    SELECT split_part(t.dir, '/', 1)::uuid, rtrim(substr(t.dir, 38), '/'),
           t.files, t.bytes, t.not_compared, t.read_in_full,
           split_part(c.base, '/', 1)::uuid, rtrim(substr(c.base, 38), '/'), c.files, now()
    FROM fc_top t LEFT JOIN best c ON c.top = t.dir
    WHERE EXISTS (SELECT 1 FROM libraries l WHERE l.id = split_part(t.dir, '/', 1)::uuid)
    """,
)


def choose(order: list[int], counts: list[tuple[int, int, int, int]]) -> list[int]:
    """The folders of ``order`` that can go together. ``counts``: ``(folder, file, how often
    it is in there, how many copies there are)``. A folder is left out when a file in it
    would lose its last copy, given the folders taken before."""
    files: dict[int, list[tuple[int, int]]] = {}
    left: dict[int, int] = {}
    for folder, file, times, copies in counts:
        files.setdefault(folder, []).append((file, times))
        left[file] = copies
    taken = []
    for folder in order:
        inside = files.get(folder, [])
        if inside and all(left[file] > times for file, times in inside):
            for file, times in inside:
                left[file] -= times
            taken.append(folder)
    return taken


async def run() -> dict:
    """Work out all copied folders again and replace the stored ones."""
    async with db.SessionLocal() as session:
        for step in _FIND:
            await session.execute(
                text(step), {"min_files": MIN_FILES} if ":min_files" in step else {}
            )
        # The largest first; of equal ones the one that lies deeper.
        order = list((await session.execute(text(
            "SELECT no FROM fc_top ORDER BY bytes DESC, files DESC,"
            " cardinality(string_to_array(dir, '/')) DESC, dir"
        ))).scalars())
        counts = [tuple(r) for r in (await session.execute(text(_COUNTS))).all()]
        chosen = await asyncio.to_thread(choose, order, counts)
        del counts
        for step in _STORE:
            names = {"chosen": chosen, "max_copies": MAX_COPIES}
            await session.execute(
                text(step), {n: v for n, v in names.items() if f":{n}" in step}
            )
        found, size = (
            await session.execute(
                select(func.count(), func.coalesce(func.sum(FolderCopy.bytes), 0))
            )
        ).one()
        await session.commit()
    log.info("Copied folders: %d found, %d bytes in them", found, size)
    return {"folders": found, "bytes": int(size)}


# One folder, as of now. ``other`` has every file with the same samples, also those the
# caller may not see: they can show that samples prove nothing, but are not counted.
_MINE = """
CREATE TEMP TABLE fc_mine ON COMMIT DROP AS
SELECT id, rel_path, size, quick_hash, {comparable} AS comparable
FROM items
WHERE library_id = :lib AND status = 'active' AND size > 0 AND rel_path LIKE :like{scope}
"""
_HOME = """home AS (
    SELECT host, root, root || CASE WHEN fold THEN lower(:under) ELSE :under END AS folder
    FROM every WHERE id = :lib
)"""
_OVERLAPPING = f"""
WITH every AS MATERIALIZED ({_LIBRARIES}), {_HOME}
SELECT l.id FROM every l JOIN home ON home.host = l.host
WHERE l.id <> :lib AND (starts_with(l.root, home.folder) OR starts_with(home.folder, l.root))
"""
#: What only other libraries list in the folder. As in ``fc_extra``.
_MINE_TOO = f"""
WITH every AS MATERIALIZED ({_LIBRARIES}), {_HOME}
INSERT INTO fc_mine
SELECT DISTINCT ON (r.rel) i.id, r.rel, i.size, i.quick_hash,
       {{comparable_i}} AND l.ok AND o.id IS NULL
FROM items i JOIN every l ON l.id = i.library_id CROSS JOIN home
CROSS JOIN LATERAL (SELECT substr(l.root || i.rel_path, length(home.root) + 1) AS rel) r
LEFT JOIN items o ON o.library_id = :lib AND o.rel_path = r.rel
WHERE i.library_id = ANY(:others) AND i.status = 'active' AND i.size > 0
  AND starts_with({_PLACE}, home.folder) AND {{visible}}
  AND NOT EXISTS (SELECT 1 FROM fc_mine m WHERE m.id = o.id)
ORDER BY r.rel, l.ok DESC, i.id
"""
_CHECK = f"""
WITH every AS MATERIALIZED ({_LIBRARIES}), {_HOME}, other AS MATERIALIZED (
    SELECT i.id, i.size, i.content_hash, i.quick_hash, i.mid_hash, i.inode,
           CASE WHEN l.host = '' THEN i.path END AS path, i.status = 'active' AS active, l.ok,
           -- Also when another library lists the file.
           i.library_id = :lib AND starts_with(i.rel_path, :under)
             OR l.host = home.host AND (
                 starts_with({_PLACE}, home.folder)
                 OR l.host = '' AND starts_with(i.path, home.folder)) AS inside,
           {{visible}} AS visible,
           min(i.content_hash) OVER w AS lo, max(i.content_hash) OVER w AS hi
    FROM (SELECT DISTINCT size, quick_hash FROM fc_mine WHERE comparable) s
    -- Equal checksums have equal sizes. "+ 0" hides that second condition from the
    -- planner, which would take both for independent and expect next to no rows.
    JOIN items i ON i.quick_hash = s.quick_hash AND i.size + 0 = s.size
    JOIN every l ON l.id = i.library_id
    CROSS JOIN home
    WHERE {{comparable_i}}
    WINDOW w AS (PARTITION BY i.size, i.quick_hash, i.mid_hash)
), keyed AS MATERIALIZED (
    SELECT *, {_KEY} AS key FROM other
), told AS (
    -- Another name or another listing of a file in the folder is no copy of it.
    SELECT *, active AND ok AND visible AND NOT inside
        AND NOT (inode IS NOT NULL
                 AND bool_or(active AND inside) OVER (PARTITION BY key, inode))
        AND NOT (path IS NOT NULL
                 AND bool_or(active AND inside) OVER (PARTITION BY key, path)) AS copy
    FROM keyed
), found AS (
    SELECT key, bool_or(copy) AS copied,
           coalesce(bool_or(copy AND content_hash IS NOT NULL), false) AS in_full
    FROM told GROUP BY key
), result AS MATERIALIZED (
    SELECT m.id, m.rel_path, m.size, m.comparable,
           m.comparable AND coalesce(f.copied, false) AS copied,
           f.in_full AND k.content_hash IS NOT NULL AS in_full
    FROM fc_mine m LEFT JOIN keyed k ON k.id = m.id LEFT JOIN found f ON f.key = k.key
), totals AS (
    SELECT count(*) AS files, count(*) FILTER (WHERE copied) AS copied,
           count(*) FILTER (WHERE copied AND NOT in_full) AS by_samples,
           count(*) FILTER (WHERE NOT comparable) AS not_compared,
           coalesce(sum(size) FILTER (WHERE comparable AND NOT copied), 0) AS only_here_bytes
    FROM result
)
SELECT totals.*, r.id, r.rel_path, r.size
FROM totals LEFT JOIN (
    SELECT id, rel_path, size FROM result WHERE comparable AND NOT copied
    ORDER BY size DESC, rel_path LIMIT :limit
) r ON true
ORDER BY r.size DESC, r.rel_path
"""


async def check(session, library_id, folder: str, scope_clause=None, limit: int = 100) -> dict:
    """How much of one folder exists outside it as well, as of now, and the largest files
    that do not. ``folder`` is a relative path, "" for the whole library."""
    from filearr import rbac_sql

    scope = rbac_sql.compile_scope_fragment(scope_clause)
    under = f"{folder}/" if folder else ""
    like = under.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    comparable_i = _COMPARABLE
    for column in ("quick_hash", "symlink_target", "content_hash", "mid_hash", "size"):
        comparable_i = comparable_i.replace(column, f"i.{column}")
    names = {
        "comparable_i": comparable_i,
        "visible": f"EXISTS (SELECT 1 FROM items WHERE items.id = i.id AND ({scope}))"
        if scope else "true",
    }
    sql = _CHECK.format(**names)
    mine = _MINE.format(comparable=_COMPARABLE, scope=f" AND ({scope})" if scope else "")
    here = {"lib": library_id, "under": under}
    # A table of its own, so that Postgres knows how large the folder is.
    await session.execute(text("DROP TABLE IF EXISTS fc_mine"))
    await session.execute(text(mine), {"lib": library_id, "like": like})
    others = list((await session.execute(text(_OVERLAPPING), here)).scalars())
    if others:
        await session.execute(text(_MINE_TOO.format(**names)), {**here, "others": others})
    await session.execute(text("ANALYZE fc_mine"))
    rows = (
        await session.execute(text(sql), {**here, "limit": limit})
    ).all()
    t = rows[0]
    return {
        "files": t.files,
        "copied": t.copied,
        "copied_by_samples": t.by_samples,
        "not_compared": t.not_compared,
        "only_here": t.files - t.copied - t.not_compared,
        "only_here_bytes": int(t.only_here_bytes),
        "largest_only_here": [
            {"id": x.id, "rel_path": x.rel_path, "size": x.size} for x in rows if x.id
        ],
    }


def report(params, scope_clause=None):
    copy_library = aliased(Library)
    stmt = (
        select(
            FolderCopy.library_id,
            Library.name.label("library"),
            FolderCopy.folder,
            FolderCopy.files,
            FolderCopy.bytes,
            FolderCopy.not_compared,
            FolderCopy.read_in_full,
            copy_library.name.label("copy_library"),
            FolderCopy.copy_folder,
            FolderCopy.copy_files,
            FolderCopy.checked_at,
        )
        .join(Library, Library.id == FolderCopy.library_id)
        .outerjoin(copy_library, copy_library.id == FolderCopy.copy_library_id)
        .order_by(FolderCopy.bytes.desc(), Library.name, FolderCopy.folder)
    )
    if params.library_id is not None:
        stmt = stmt.where(FolderCopy.library_id == params.library_id)
    if scope_clause is not None:
        # The rows name folders in other libraries, which this caller may not see.
        stmt = stmt.where(false())
    return stmt


def row(r: Any) -> dict:
    return {
        "library_id": str(r.library_id),
        "library": r.library,
        "folder": r.folder or "/",
        "files": r.files,
        "size": int(r.bytes),
        "not_compared": r.not_compared,
        "compared": "in full" if r.read_in_full else "by samples",
        "copy_library": r.copy_library or "",
        # No folder: all its files have more than MAX_COPIES copies.
        "copy_folder": "many places" if r.copy_folder is None
        else (r.copy_folder or "/") if r.copy_library else "",
        "files_there": r.copy_files or 0,
        "checked_at": r.checked_at.isoformat(),
    }

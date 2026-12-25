"""Listing one folder of a library, fast on a library of a million files.

There is no folder table: folders exist only as prefixes of ``items.rel_path``.
Two partial indexes over the browsable rows (not trashed, not a sidecar) answer
the two questions a folder page asks:

* ``ix_items_folder_files`` on the folder part of the path: the files directly in
  a folder, in name order, without reading the folders below it;
* ``ix_items_browse_path`` on the path in byte order: the next subfolder is the
  first path after everything under the current one, so finding the names takes
  one index probe per subfolder however many files they hold. The count beside
  each name is an index-only count of its range.
"""

from __future__ import annotations

from sqlalchemy import text

#: The rows both indexes hold. Queries must repeat these texts literally, or
#: Postgres does not see that the index applies.
BROWSABLE = "status <> 'trashed' AND sidecar_of IS NULL"
#: The rows of ``ix_items_missing_path``: browsable files that are gone from the disk.
MISSING = "status = 'missing' AND sidecar_of IS NULL"
#: ``a/b/c.jpg`` -> ``a/b/``; a file in the library root -> ``''``.
FOLDER_OF = "regexp_replace(rel_path, '[^/]*$', '')"

# ``~>=~`` and ``~<~`` compare bytes, as the index does. '0' is the character
# after '/', so ``folder/`` <= path < ``folder0`` is exactly what is below it.
_SUBFOLDERS = """
WITH RECURSIVE seg(name) AS (
  (SELECT split_part(substr(rel_path, :plen + 1), '/', 1) FROM items
    WHERE {where} AND rel_path ~>=~ CAST(:prefix AS text)
    ORDER BY rel_path USING ~<~ LIMIT 1)
  UNION ALL
  SELECT (SELECT split_part(substr(rel_path, :plen + 1), '/', 1) FROM items
    WHERE {where} AND rel_path ~>=~ (CAST(:prefix AS text) || seg.name || '0')
    ORDER BY rel_path USING ~<~ LIMIT 1)
  FROM seg WHERE seg.name IS NOT NULL
)
"""

_PAGE = """
, page AS (
  SELECT name FROM seg WHERE name IS NOT NULL ORDER BY name LIMIT :limit OFFSET :offset
)
SELECT t.total, p.name, c.item_count, m.missing_count
FROM (SELECT count(name) AS total FROM seg) t
LEFT JOIN page p ON true
LEFT JOIN LATERAL (
  SELECT count(*) AS item_count FROM items
  WHERE library_id = :lib AND {browsable}{scope}
    AND rel_path ~>=~ (CAST(:prefix AS text) || p.name || '/')
    AND rel_path ~<~ (CAST(:prefix AS text) || p.name || '0')
) c ON p.name IS NOT NULL
LEFT JOIN LATERAL (
  SELECT count(*) AS missing_count FROM items
  WHERE library_id = :lib AND {missing}{scope}
    AND rel_path ~>=~ (CAST(:prefix AS text) || p.name || '/')
    AND rel_path ~<~ (CAST(:prefix AS text) || p.name || '0')
) m ON p.name IS NOT NULL
ORDER BY p.name
"""


def _and_scope(scope: str) -> str:
    return f" AND ({scope})" if scope else ""


async def subfolders(
    session, library_id, folder: str, scope: str, *, limit: int, offset: int
) -> tuple[list[dict], int]:
    """``([{name, item_count, missing_count}], total)``: the folders directly in
    ``folder``, by name. The counts cover everything below; the missing files are
    part of ``item_count``. ``scope`` is the caller's compiled access predicate, or
    empty."""
    prefix = f"{folder}/" if folder else ""
    where = (
        f"library_id = :lib AND {BROWSABLE}{_and_scope(scope)}"
        " AND position('/' in substr(rel_path, :plen + 1)) > 0"
    )
    params = {
        "lib": str(library_id), "prefix": prefix, "plen": len(prefix),
        "limit": limit, "offset": offset,
    }
    if folder:
        where += " AND rel_path ~<~ CAST(:upper AS text)"
        params["upper"] = f"{folder}0"
    sql = _SUBFOLDERS.format(where=where) + _PAGE.format(
        browsable=BROWSABLE, missing=MISSING, scope=_and_scope(scope)
    )
    rows = (await session.execute(text(sql), params)).all()
    found = [
        {"name": r.name, "item_count": r.item_count, "missing_count": r.missing_count}
        for r in rows if r.name is not None
    ]
    return found, rows[0].total


async def files_in(
    session, library_id, folder: str, scope: str, *, limit: int, offset: int
) -> tuple[int, int, list]:
    """``(total, missing, rows)``: the files directly in ``folder``, by name.
    ``missing`` of the ``total`` are gone from the disk."""
    where = (
        f"library_id = :lib AND {BROWSABLE}{_and_scope(scope)} AND {FOLDER_OF} = :folder"
    )
    params = {"lib": str(library_id), "folder": f"{folder}/" if folder else ""}
    total = (
        await session.execute(text(f"SELECT count(*) FROM items WHERE {where}"), params)
    ).scalar_one()
    prefix = params["folder"]
    # The range keeps it to one folder's part of the small index of missing files.
    below = " AND rel_path ~>=~ CAST(:folder AS text) AND rel_path ~<~ CAST(:upper AS text)"
    missing = (
        await session.execute(
            text(
                f"SELECT count(*) FROM items WHERE library_id = :lib AND {MISSING}"
                f"{_and_scope(scope)} AND {FOLDER_OF} = :folder{below if prefix else ''}"
            ),
            {**params, **({"upper": f"{folder}0"} if prefix else {})},
        )
    ).scalar_one()
    rows = (
        await session.execute(
            text(
                "SELECT id, rel_path, filename, file_category, file_group, size, title, year,"
                " status, mtime"
                f" FROM items WHERE {where}"
                " ORDER BY filename LIMIT :limit OFFSET :offset"
            ),
            {**params, "limit": limit, "offset": offset},
        )
    ).all()
    return total, missing, rows

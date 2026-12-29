"""A scan asks for a new search document for every row it wrote that no extract job
will refresh: companion files and symlinks (live 2026-12-28: about 3,000 stale
documents a night, repaired by the nightly check only)."""

from __future__ import annotations

import os

from sqlalchemy import select

from filearr.models import Item, Library

from .test_scan_paths_t6 import _run_scoped, scan_env  # noqa: F401


async def _scan(env, monkeypatch, lib_id) -> tuple[dict[str, int], set[str]]:
    """How often each file was sent to search, and which were sent to extraction."""
    from filearr.tasks import index_sync

    search: list[str] = []
    extract: list[str] = []

    async def _sync(*, item_ids):
        search.extend(item_ids)

    async def _extract(item_ids, scan_run_id=None):
        extract.extend(item_ids)

    monkeypatch.setattr(index_sync.sync_items, "defer_async", _sync)
    monkeypatch.setattr(env["scan"], "_defer_extract_batch", _extract)
    async with env["maker"]() as s:
        await _run_scoped(env["scan"], s, await s.get(Library, lib_id), None)
        names = {str(i.id): i.rel_path for i in (await s.execute(select(Item))).scalars()}
    return {n: search.count(i) for i, n in names.items() if i in search}, {
        names[i] for i in extract
    }


async def test_companion_files_and_links_reach_search(scan_env, tmp_path, monkeypatch):  # noqa: F811
    (tmp_path / "film.mkv").write_bytes(b"film")
    (tmp_path / "film.nfo").write_text("<movie><title>Film</title></movie>")
    # Without a film beside them nothing else asks for their search documents.
    for folder in ("a", "b"):
        (tmp_path / folder).mkdir()
    (tmp_path / "a/alone.nfo").write_text("<movie/>")
    (tmp_path / "b/link.mkv").symlink_to(tmp_path / "film.mkv")
    async with scan_env["maker"]() as s:
        lib = Library(name="L", root_path=str(tmp_path))
        s.add(lib)
        await s.commit()
        lib_id = lib.id

    search, extract = await _scan(scan_env, monkeypatch, lib_id)
    assert extract == {"film.mkv"}
    # film.mkv: its title came from the companion. Each of them once.
    assert search == {"film.mkv": 1, "film.nfo": 1, "a/alone.nfo": 1, "b/link.mkv": 1}

    for name in ("film.nfo", "a/alone.nfo", "film.mkv"):
        os.utime(tmp_path / name, (1_700_000_000, 1_700_000_000))
    search, extract = await _scan(scan_env, monkeypatch, lib_id)
    assert extract == {"film.mkv"}  # its extract job updates search by itself
    assert search == {"film.nfo": 1, "a/alone.nfo": 1}

    search, _ = await _scan(scan_env, monkeypatch, lib_id)
    assert search == {}  # nothing changed, nothing written

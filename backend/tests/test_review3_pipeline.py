"""Review-3 pipeline fixes: blocking work off the event loop, scans that survive a
changing share, and search documents that follow a status change."""

from __future__ import annotations

import asyncio
import os
import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from filearr.models import Item, ItemStatus, Library
from filearr.tasks import scan as scan_mod

from .test_scan_paths_t6 import _run_scoped, scan_env  # noqa: F401 - fixture


async def _scan(maker, root, *, name="L"):
    async with maker() as s:
        lib = (await s.execute(select(Library))).scalars().first()
        if lib is None:
            lib = Library(name=name, root_path=str(root))
            s.add(lib)
            await s.commit()
            await s.refresh(lib)
        _, stats = await _run_scoped(scan_mod, s, lib, None)
    async with maker() as s:
        items = {i.rel_path: i for i in (await s.execute(select(Item))).scalars()}
    return stats, items


@pytest.fixture
def synced(monkeypatch):
    """Ids handed to the search sync, in order."""
    from filearr.tasks import index_sync

    ids: list[str] = []

    async def _record(item_ids):
        ids.extend(item_ids)

    def install():
        monkeypatch.setattr(index_sync.sync_items, "defer_async", _record)
        return ids

    return install


async def test_deleted_and_returned_files_are_synced_to_search(scan_env, synced, tmp_path):  # noqa: F811
    ids = synced()
    f = tmp_path / "a.mkv"
    f.write_bytes(b"a")
    (tmp_path / "b.mkv").write_bytes(b"b")
    _, items = await _scan(scan_env["maker"], tmp_path)
    a = str(items["a.mkv"].id)
    assert ids == []
    stat = f.stat()
    f.unlink()
    _, items = await _scan(scan_env["maker"], tmp_path)
    assert items["a.mkv"].status == ItemStatus.missing and ids == [a]
    f.write_bytes(b"a")
    os.utime(f, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    _, items = await _scan(scan_env["maker"], tmp_path)
    assert items["a.mkv"].status == ItemStatus.active and ids == [a, a]


async def test_changed_file_forgets_its_old_hashes(scan_env, tmp_path):  # noqa: F811
    """They describe other bytes, and without them the next scan queues the file
    again if this one dies before its extract jobs are queued."""
    f = tmp_path / "a.mkv"
    f.write_bytes(b"old")
    maker = scan_env["maker"]
    await _scan(maker, tmp_path)
    async with maker() as s:
        await s.execute(text("UPDATE items SET quick_hash='q', mid_hash='m', content_hash='c'"))
        await s.commit()
    _, items = await _scan(maker, tmp_path)
    assert items["a.mkv"].quick_hash == "q"  # unchanged file: kept
    f.write_bytes(b"new contents")
    _, items = await _scan(maker, tmp_path)
    it = items["a.mkv"]
    assert (it.quick_hash, it.mid_hash, it.content_hash) == (None, None, None)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
async def test_unreadable_folder_is_not_tombstoned(scan_env, tmp_path):  # noqa: F811
    for d in ("locked/deep", "open"):
        (tmp_path / d).mkdir(parents=True)
        (tmp_path / d / "f.mkv").write_bytes(b"x")
    (tmp_path / "stays.mkv").write_bytes(b"x")  # else the empty-mount guard steps in
    await _scan(scan_env["maker"], tmp_path)
    (tmp_path / "open" / "f.mkv").unlink()
    (tmp_path / "locked").chmod(0)
    try:
        stats, items = await _scan(scan_env["maker"], tmp_path)
    finally:
        (tmp_path / "locked").chmod(0o755)
    assert items["locked/deep/f.mkv"].status == ItemStatus.active
    assert items["open/f.mkv"].status == ItemStatus.missing
    assert stats["permission_denied"] == 1 and stats["missing"] == 1


def test_walk_skips_what_vanishes_but_not_the_root(tmp_path, monkeypatch):
    from filearr.presets import build_library_spec

    spec = build_library_spec(Library(name="L", root_path=str(tmp_path)))
    (tmp_path / "gone").mkdir()
    for n in ("a.mkv", "b.mkv"):
        (tmp_path / n).write_bytes(b"x")
    audit = scan_mod.WalkAudit()
    seen = []
    for _path, rel, *_ in scan_mod.walk(str(tmp_path), spec, audit=audit):
        seen.append(rel)
        if (tmp_path / "gone").exists():
            (tmp_path / "gone").rmdir()
    assert sorted(seen) == ["a.mkv", "b.mkv"] and audit.vanished == 1
    with pytest.raises(FileNotFoundError):
        list(scan_mod.walk(str(tmp_path / "nope"), spec, audit=audit))


async def test_move_detection_reads_only_same_size_files_off_the_loop(monkeypatch):
    from filearr.tasks import move

    read: list[tuple[str, bool]] = []

    def _quick(path, size):
        read.append((path, threading.current_thread() is threading.main_thread()))
        return "h"

    monkeypatch.setattr(move, "quick_hash", _quick)
    monkeypatch.setattr(move, "mid_hash", lambda p, s: None)

    def item(path, size, quick=None):
        return Item(path=path, rel_path=path, size=size, quick_hash=quick)

    candidate = item("old", 10, "other")
    news = [item("same", 10), item("bigger", 11), item("smaller", 9)]

    class _Session:
        async def flush(self): ...

    stats = await move.detect_moves(_Session(), [candidate], news, 0, compute_content=False)
    assert read == [("same", False)]
    assert stats == {"moved": 0, "move_ambiguous": 0}


async def test_thumbnail_rendering_leaves_the_loop_free(monkeypatch):
    from filearr.config import get_settings
    from filearr.tasks import thumbs as tt

    entered, release = threading.Event(), threading.Event()

    def _slow(path, tier, settings):
        entered.set()
        assert release.wait(5)

    async def _no_art(session, item):
        return None

    monkeypatch.setattr(tt.th, "generate_image_thumb", _slow)
    monkeypatch.setattr(tt, "_artwork_sidecar_path", _no_art)
    it = Item(path="/x.jpg", rel_path="x.jpg", file_category="image")
    task = asyncio.create_task(tt._resolve_source(None, it, 0, get_settings()))
    await asyncio.to_thread(entered.wait, 5)
    release.set()  # only reachable because the loop kept running
    assert await task is None


def test_model_render_is_killed_when_it_hangs(tmp_path, monkeypatch):
    from filearr import thumbs as th
    from filearr.config import get_settings

    model = tmp_path / "m.stl"
    model.write_bytes(b"solid x")
    s = get_settings().model_copy(update={"thumb_ffmpeg_timeout_s": 0.2})
    sleeper = tmp_path / "python"
    sleeper.write_text("#!/bin/sh\nexec sleep 30\n")
    sleeper.chmod(0o755)
    monkeypatch.setattr(th.sys, "executable", str(sleeper))
    start = datetime.now(UTC)
    assert th.generate_model3d_thumb(str(model), th.TIER_GRID, s) is None
    assert datetime.now(UTC) - start < timedelta(seconds=5)


async def test_parallel_failed_logins_are_all_counted(scan_env, monkeypatch):  # noqa: F811
    from filearr import ratelimit
    from filearr.config import get_settings
    from filearr.models import AuthRateLimit

    monkeypatch.setattr(get_settings(), "auth_ratelimit_enabled", True)
    monkeypatch.setattr(get_settings(), "auth_ratelimit_max_attempts", 8)
    maker = scan_env["maker"]
    async with maker() as s:
        await s.execute(text("DELETE FROM auth_rate_limits"))
        await s.commit()
    locked = await asyncio.gather(
        *(ratelimit.register_failure("Eve", "203.0.113.9") for _ in range(8))
    )
    async with maker() as s:
        rows = (await s.execute(select(AuthRateLimit))).scalars().all()
        await s.execute(text("DELETE FROM auth_rate_limits"))
        await s.commit()
    assert [r.attempts for r in rows] == [8, 8]
    assert locked.count(True) == 1

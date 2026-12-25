"""A scan holds compact records, not ORM rows, and leaves unchanged files alone."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text, update

from filearr.models import Item, ItemStatus
from filearr.tasks.scan import LAST_SEEN_REFRESH_DAYS
from tests.test_move_detection import _mk_library, _run_scan, _write, session  # noqa: F401

pytestmark = pytest.mark.asyncio


async def _versions(session, lib):  # noqa: F811
    """{rel_path: xmin}: a row's xmin changes exactly when the row is written."""
    rows = await session.execute(
        text("SELECT rel_path, xmin::text FROM items WHERE library_id = :l"), {"l": str(lib.id)}
    )
    return dict(rows.all())


async def _scan_twice(session, tmp_path, name):  # noqa: F811
    root = tmp_path / "lib"
    for n in ("a.mkv", "b.mkv", "sub/c.mkv"):
        _write(root / n, n.encode() * 50)
    lib = await _mk_library(session, root, name)
    await _run_scan(session, lib)
    return root, lib


async def test_unchanged_files_are_not_written(session, tmp_path):  # noqa: F811
    root, lib = await _scan_twice(session, tmp_path, "compact-unchanged")
    before = await _versions(session, lib)
    _write(root / "b.mkv", b"new content, new size")
    stats = await _run_scan(session, lib)
    after = await _versions(session, lib)
    assert stats["changed"] == 1 and stats["seen"] == 3
    assert {p for p in before if before[p] != after[p]} == {"b.mkv"}


async def test_last_seen_is_refreshed_once_it_is_old(session, tmp_path):  # noqa: F811
    _, lib = await _scan_twice(session, tmp_path, "compact-lastseen")
    old = datetime.now(UTC) - timedelta(days=LAST_SEEN_REFRESH_DAYS + 7)
    await session.execute(
        update(Item)
        .where(Item.library_id == lib.id, Item.filename == "a.mkv")
        .values(last_seen=old)
    )
    await session.commit()
    await _run_scan(session, lib)
    seen = (
        await session.execute(
            select(Item.last_seen).where(Item.library_id == lib.id, Item.filename == "a.mkv")
        )
    ).scalar_one()
    assert datetime.now(UTC) - seen < timedelta(minutes=5)


async def test_a_file_trashed_during_the_scan_stays_trashed(session, tmp_path):  # noqa: F811
    """The scan compared against what it loaded at its start, possibly hours ago."""
    from filearr.tasks import scan as scan_mod

    root, lib = await _scan_twice(session, tmp_path, "compact-trash")
    (root / "a.mkv").unlink()
    original = scan_mod._mark_missing

    async def trash_first(s, ids):
        await s.execute(update(Item).where(Item.id.in_(ids)).values(status=ItemStatus.trashed))
        await original(s, ids)

    scan_mod._mark_missing = trash_first
    try:
        await _run_scan(session, lib)
    finally:
        scan_mod._mark_missing = original
    status = (
        await session.execute(
            select(Item.status).where(Item.library_id == lib.id, Item.filename == "a.mkv")
        )
    ).scalar_one()
    assert status == ItemStatus.trashed


async def test_missing_files_are_dated_and_removed_ones_come_back(session, tmp_path):  # noqa: F811
    from filearr import missing_files

    root, lib = await _scan_twice(session, tmp_path, "compact-missing")
    mine = (
        select(Item).where(Item.library_id == lib.id, Item.filename == "a.mkv")
        .execution_options(populate_existing=True)
    )
    body, stat = (root / "a.mkv").read_bytes(), (root / "a.mkv").stat()
    (root / "a.mkv").unlink()
    await _run_scan(session, lib)
    a = await session.scalar(mine)
    a_id, since = a.id, a.missing_since
    assert a.status == ItemStatus.missing and since is not None
    await _run_scan(session, lib)
    assert (await session.scalar(mine)).missing_since == since  # the first time counts
    await session.execute(
        update(Item).where(Item.id == a_id).values(missing_since=since - timedelta(days=2))
    )
    await missing_files.remove(session, lib.id, "", None, datetime.now(UTC))
    await _run_scan(session, lib)
    assert (await session.scalar(mine)).status == ItemStatus.trashed
    # The very same file again: neither its size nor its date differs.
    _write(root / "a.mkv", body)
    os.utime(root / "a.mkv", ns=(stat.st_atime_ns, stat.st_mtime_ns))
    await _run_scan(session, lib)
    a = await session.scalar(mine)
    assert (a.id, a.status, a.deleted_at, a.missing_since) == (a_id, ItemStatus.active, None, None)

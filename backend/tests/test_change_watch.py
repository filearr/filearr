"""Warnings about unusual changes: what counts, what does not, and the real scan."""

from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from filearr import change_watch as cw
from filearr import health
from filearr.alerts import ops
from filearr.models import AlertEvent, AlertRule, ChangeWarning, Library
from tests.test_move_detection import (  # noqa: F401
    _hash_all,
    _mk_library,
    _run_scan,
    _write,
    session,
)

JPG = b"\xff\xd8\xff\xe0" + b"picture " * 40


def _noise(i: int = 0) -> bytes:
    return b"\x9d\x01" + i.to_bytes(4, "big") + os.urandom(300)


# ------------------------------------------------------------------ the parts
def test_what_a_file_may_start_with():
    ok = {
        "jpg": JPG, "png": JPG, "mp4": b"\0\0\0\x20ftypisom", "mov": b"\0\0\0\x08wide",
        "mp3": b"\xff\xfb\x90\x00", "pdf": b"\n\n%PDF-1.4", "docx": b"PK\x03\x04",
        "txt": b"hello\n", "xml": "﻿<a/>".encode("utf-16"), "cr2": b"II*\x00",
    }
    for ext, head in ok.items():
        assert cw.fits(ext, head) is True, ext
    for ext in ("jpg", "mp4", "docx", "txt", "mkv"):
        assert cw.fits(ext, _noise()) is False, ext
    assert cw.fits("jpg", b"") is None and cw.fits("blend", _noise()) is None


def _known(**kw):
    return SimpleNamespace(**{"seen": False, "status": "active", "id": "1", **kw})


def _settle(existing, arrived, **kw):
    w = cw.Watch(existing)
    for rel in arrived:
        w.arrived(rel)
    return w.settle(**{"full": True, "changed": 0, "gone": [], "moved": set(), **kw})


def test_a_new_ending_counts_only_where_the_original_is_gone():
    old = {f"a/b/{i}.jpg": _known() for i in range(30)}
    h = _settle(old, [f"{r}.LOCKED" for r in old])
    assert (h.ending, h.ending_count, h.folder) == (".locked", 30, "a/b")
    h = _settle(old, [f"{r}.id-{i}.[x@y.z].wcry" for i, r in enumerate(old)])
    assert (h.ending, h.ending_count) == (".wcry", 30)
    sidecars = {r: _known(seen=True) for r in old}
    assert _settle(sidecars, [f"{r}.xmp" for r in old]).ending is None
    assert _settle(old, [f"{r}.locked" for r in list(old)[:19]]).ending is None
    assert _settle(old, [f"{r}.x" for r in old], moved={"1"}).ending is None
    assert _settle(old, ["a/.hidden", "plain", "x/0.jpg.locked"]).ending is None


def test_the_folder_that_holds_nearly_all():
    assert cw._common_folder([]) == ""
    assert cw._common_folder(["a/1", "b/2"]) == ""
    assert cw._common_folder([f"p/q/{i}/x" for i in range(9)] + ["p/q/z"]) == "p/q"


def _hints(**kw):
    return cw.Hints(**{
        "full": True, "before": 1000, "changed": 0, "changed_sample": [], "gone": 0,
        "gone_sample": [], "ending": None, "ending_count": 0, "ending_sample": [], "folder": "",
        **kw,
    })


def test_shares_of_the_library():
    def warns(limit=20, looked=None, **kw):
        return cw.judge(_hints(**kw), looked or cw.Looked(), limit)

    assert warns(changed=199) is None
    assert warns(changed=150, gone=50)["severity"] == "warn"
    assert warns(changed=200, full=False) is None  # one folder is no share of a library
    assert warns(changed=99, before=100) is None
    assert warns(changed=200, limit=30) is None
    # A folder that is excluded now is still on the disk.
    assert warns(gone=900, looked=cw.Looked(gone_checked=200, gone_really=0)) is None


def test_unreadable_files():
    def bad(n, of):
        looked = cw.Looked(checked=of, unreadable=["x.jpg"] * n)
        return cw.judge(_hints(changed=of, full=False), looked, 20)

    assert bad(10, 40)["severity"] == "problem"
    assert bad(9, 9) is None and bad(10, 41) is None


def test_looking_stops_at_the_deadline(tmp_path):
    _write(tmp_path / "a.jpg", JPG)
    h = _hints(changed_sample=["a.jpg", "missing.jpg"])
    assert cw.look(str(tmp_path), h, time.monotonic() + 5).checked == 1
    assert cw.look(str(tmp_path), h, time.monotonic() - 1).checked == 0


# ------------------------------------------------------------------ the real scan
async def _library(s, root, name, count=120, **kw):
    for i in range(count):
        _write(root / "pics" / f"{i}.jpg", JPG + str(i).encode())
    lib = await _mk_library(s, root, name)
    for key, value in kw.items():
        setattr(lib, key, value)
    await s.commit()
    await _run_scan(s, lib)
    assert await _open(s, lib) is None  # a first scan is not unusual
    return lib


async def _open(s, lib):
    return (
        await s.execute(
            select(ChangeWarning)
            .where(ChangeWarning.library_id == lib.id, ChangeWarning.checked_at.is_(None))
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


@pytest.mark.asyncio
@pytest.mark.parametrize("only_pictures", [False, True])
async def test_files_locked_by_ransomware(session, tmp_path, only_pictures):  # noqa: F811
    """Also when the library takes pictures only, and so skips the new files."""
    root = tmp_path / "lib"
    name = f"watch-lock-{only_pictures}"
    lib = await _library(
        session, root, name, enabled_categories=["image"] if only_pictures else []
    )
    for i in range(40):
        (root / "pics" / f"{i}.jpg").unlink()
        _write(root / "pics" / f"{i}.jpg.locked", _noise(i))
    await _run_scan(session, lib)
    w = await _open(session, lib)
    assert w.severity == "problem"
    words, detail = cw.describe(lib.name, w.facts)
    assert words == f"40 files in {name}/pics now end in .locked"
    assert "40 vanished" in detail and ".jpg.locked" in detail

    # A quiet scan after it neither repeats nor clears the warning.
    first = w.id
    await _run_scan(session, lib)
    assert (await _open(session, lib)).id == first


@pytest.mark.asyncio
async def test_files_encrypted_in_place_and_a_retag(session, tmp_path):  # noqa: F811
    root = tmp_path / "lib"
    lib = await _library(session, root, "watch-place")
    for i in range(120):
        _write(root / "pics" / f"{i}.jpg", JPG + b"new tag" + str(i).encode())
    await _run_scan(session, lib)
    w = await _open(session, lib)
    assert w.severity == "warn" and "can still be opened" in cw.describe("x", w.facts)[1]
    for i in range(15):  # far below any share of the library
        _write(root / "pics" / f"{i}.jpg", _noise(i))
    await _run_scan(session, lib)
    worse = await _open(session, lib)
    assert (worse.id, worse.severity, worse.facts["unreadable"]) == (w.id, "problem", 15)
    for i in range(120):  # a milder finding does not replace it
        _write(root / "pics" / f"{i}.jpg", JPG + b"again and again" + str(i).encode())
    await _run_scan(session, lib)
    assert (await _open(session, lib)).severity == "problem"


@pytest.mark.asyncio
async def test_harmless_changes(session, tmp_path):  # noqa: F811
    root = tmp_path / "lib"
    lib = await _library(session, root, "watch-calm")
    await _hash_all(session, lib)
    (root / "pics").rename(root / "photos")  # moved
    await _run_scan(session, lib)
    assert await _open(session, lib) is None
    for i in range(40):  # compressed
        (root / "photos" / f"{i}.jpg").unlink()
        _write(root / "photos" / f"{i}.jpg.gz", b"\x1f\x8b\x08" + _noise(i))
    await _run_scan(session, lib)
    assert await _open(session, lib) is None
    lib.exclude_globs = ["photos/"]  # excluded, still there
    await session.commit()
    await _run_scan(session, lib)
    assert await _open(session, lib) is None


@pytest.mark.asyncio
async def test_switched_off(session, tmp_path):  # noqa: F811
    root = tmp_path / "lib"
    lib = await _library(session, root, "watch-off", change_limit_pct=0)
    for i in range(120):
        _write(root / "pics" / f"{i}.jpg", _noise(i))
    await _run_scan(session, lib)
    assert await _open(session, lib) is None


@pytest.mark.asyncio
async def test_a_failing_check_does_not_fail_the_scan(session, tmp_path, monkeypatch):  # noqa: F811
    root = tmp_path / "lib"
    lib = await _library(session, root, "watch-broken")

    def boom(*a):
        raise RuntimeError("no")

    monkeypatch.setattr(cw, "look", boom)
    _write(root / "pics" / "0.jpg", _noise())
    assert (await _run_scan(session, lib))["changed"] == 1


@pytest.mark.asyncio
async def test_alert_health_page_and_marking_as_checked(session, tmp_path):  # noqa: F811
    from sqlalchemy.ext.asyncio import async_sessionmaker

    await ops.seed_system_alert_rules(async_sessionmaker(session.bind, expire_on_commit=False))
    await session.execute(
        update(AlertRule).where(AlertRule.name == ops.MASS_CHANGE_RULE_NAME).values(enabled=True)
    )
    lib = Library(name="watch-alert", root_path=str(tmp_path))
    session.add(lib)
    await session.commit()
    facts = cw.judge(_hints(changed=300, changed_sample=["a.jpg"]), cw.Looked(), 20)
    await cw._keep(session, lib, None, facts)
    events = (
        await session.execute(
            select(AlertEvent).where(AlertEvent.event_type == ops.MASS_CHANGE_EVENT)
        )
    ).scalars().all()
    assert len(events) == 1
    assert "300 files in watch-alert changed or vanished" in events[0].payload["message"]
    await cw._keep(session, lib, None, facts)  # still open: no second alert for a mild one
    check = await health.check_changes(session, events[0].occurred_at)
    (finding,) = [f for f in check.findings if "watch-alert" in f.text]
    assert finding.status == "warn" and finding.warning_id

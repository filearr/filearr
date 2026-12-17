"""Import connections: the apps' messages, folder matching, the waiting list, scans."""

from __future__ import annotations

import base64
import shutil
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from filearr.import_hooks import Place, clean_path, find_place, guess_mapping, read_message
from filearr.models import ImportConnection, Item, ItemStatus, Library, PendingScan, ScanRun
from tests.test_move_detection import _mk_library, _run_scan, _write, session  # noqa: F401

TV = "/tv/Show (2020)"
SERIES = {"id": 1, "title": "Show", "path": TV}


def _file(rel, **kw):
    return {"id": 1, "relativePath": rel, "path": f"{TV}/{rel}", "size": 1, **kw}


# ------------------------------------------------------------------ messages
def test_sonarr_import_names_the_folder_and_the_file():
    m = read_message({
        "eventType": "Download", "instanceName": "Sonarr", "series": SERIES, "isUpgrade": False,
        "episodeFile": _file("Season 1/e1.mkv", sourcePath="/downloads/x/e1.mkv"),
    })
    assert m.folders == {f"{TV}/Season 1": f"{TV}/Season 1/e1.mkv"}
    assert m.app == "Sonarr" and not m.gone


def test_an_upgrade_also_covers_the_file_it_replaced():
    m = read_message({
        "eventType": "Download", "series": SERIES, "episodeFile": _file("Season 1/new.mkv"),
        "deletedFiles": [_file("Season 01/old.mkv", recycleBinPath="/recycle/old.mkv")],
    })
    assert set(m.folders) == {f"{TV}/Season 1", f"{TV}/Season 01"}
    assert m.gone


def test_a_season_pack_is_one_folder():
    files = [_file(f"Season 1/e{i}.mkv") for i in range(30)]
    m = read_message({"eventType": "Download", "series": SERIES, "episodeFiles": files})
    assert list(m.folders) == [f"{TV}/Season 1"]


def test_radarr_and_lidarr_fields():
    movie = {"title": "Film", "folderPath": "/movies/Film (2017)"}
    m = read_message({
        "eventType": "Rename", "movie": movie,
        "renamedMovieFiles": [{
            "relativePath": "b.mkv", "path": "/movies/Film (2017)/b.mkv",
            "previousRelativePath": "a.mkv", "previousPath": "/movies/Film/a.mkv",
        }],
    })
    assert set(m.folders) == {"/movies/Film (2017)", "/movies/Film"} and m.gone
    m = read_message({
        "eventType": "Download", "artist": {"path": "/music/A"},
        "trackFiles": [{"path": "/music/A/One/1.flac"}, {"path": "/music/A/Two/1.flac"}],
    })
    assert set(m.folders) == {"/music/A/One", "/music/A/Two"}


@pytest.mark.parametrize(
    ("body", "folders"),
    [
        ({"eventType": "SeriesDelete", "series": SERIES, "deletedFiles": True}, {TV}),
        ({"eventType": "SeriesDelete", "series": SERIES, "deletedFiles": False}, set()),
        ({"eventType": "EpisodeFileDelete", "series": SERIES,
          "episodeFile": _file("Season 1/e.mkv"), "deleteReason": "manual"}, {f"{TV}/Season 1"}),
        ({"eventType": "Grab", "series": SERIES}, set()),
        ({"eventType": "Health", "message": "x"}, set()),
        ({"eventType": "Test", "series": {"path": "C:\\testpath"}}, set()),
        ({"eventType": ["Download"], "series": 3, "episodeFile": "x"}, set()),
        ({"eventType": "Download", "series": {"path": TV},
          "episodeFile": {"path": "/tv/../etc/passwd"}}, {TV}),
    ],
)
def test_other_messages(body, folders):
    assert set(read_message(body).folders) == folders


def test_a_plain_request_names_a_file_or_folder():
    m = read_message({"path": "/downloads/Film/"})
    assert m.folders == {"/downloads/Film": "/downloads/Film"} and not m.gone
    m = read_message({"path": ["/a/1.mkv", "D:\\b"], "deleted": True})
    assert m.folders == {"/a/1.mkv": None, "D:/b": None} and m.gone
    for bad in ({}, {"path": ""}, {"path": []}, {"path": "Film"}, {"path": ["/a", "/a/../b"]},
                {"path": 7}, {"path": {"a": 1}}, {"path": ["/a"] * 201}):
        with pytest.raises(ValueError):
            read_message(bad)


def test_paths_are_absolute_and_plain():
    assert clean_path("D:\\TV\\Show\\") == "D:/TV/Show"
    assert clean_path("\\\\nas\\tv\\Show") == "//nas/tv/Show"
    assert clean_path("/tv//Show/") == "/tv/Show"
    assert clean_path("/odd\\name/x") == "/odd\\name/x"  # a legal Linux file name
    for bad in ("tv/Show", "/tv/../x", "", None, 7, "/a\x00b", "/"):
        assert clean_path(bad) is None


# ------------------------------------------------------------------ matching
def _lib(root, native=None):
    return SimpleNamespace(id=uuid.uuid4(), root_path=root, native_prefix=native)


def test_the_longest_and_the_own_mapping_win():
    media, kids = _lib("/data/media", "/mnt/user/media"), _lib("/data/kids")
    libs = [media, kids]
    own = [
        {"path": "/tv", "library_id": str(media.id), "folder": "TV"},
        {"path": "/tv/Kids", "library_id": str(kids.id), "folder": ""},
    ]
    assert find_place("/tv/Show/S1", own, libs) == Place(str(media.id), "TV/Show/S1")
    assert find_place("/tv/Kids/Show", own, libs) == Place(str(kids.id), "Show")
    assert find_place("/tv2/Show", own, libs) is None
    # Without a mapping: the library's own path, or its path on the host.
    assert find_place("/data/kids/Show", [], libs) == Place(str(kids.id), "Show")
    assert find_place("/mnt/user/media/TV/x", [], libs) == Place(str(media.id), "TV/x")
    win = [{"path": "D:/TV", "library_id": str(media.id), "folder": ""}]
    assert find_place("d:/tv/Show", win, libs) == Place(str(media.id), "Show")
    # The library of a mapping was deleted.
    assert find_place("/tv/Show", [{**own[0], "library_id": str(uuid.uuid4())}], libs) is None


def test_a_mapping_is_guessed_from_disk_when_there_is_one_answer(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    (a / "TV" / "Show" / "Season 1").mkdir(parents=True)
    b.mkdir()
    roots = [("A", str(a)), ("B", str(b)), ("gone", str(tmp_path / "no"))]
    want = {"path": "/tv", "library_id": "A", "folder": "TV"}
    assert guess_mapping("/tv/Show/Season 1", roots) == want
    assert guess_mapping("/tv/Other/Season 9", roots) is None
    (b / "Show" / "Season 1").mkdir(parents=True)
    assert guess_mapping("/tv/Show/Season 1", roots) is None


# ------------------------------------------------------------------ over HTTP
@pytest.fixture
async def env(pg_uri, monkeypatch, tmp_path):
    from alembic.config import Config

    from alembic import command
    from filearr import db as db_mod
    from filearr.api import import_hooks as api
    from filearr.config import get_settings
    from filearr.db import get_session
    from filearr.main import create_app
    from filearr.tasks import pending_scans

    command.upgrade(Config("alembic.ini"), "head")
    engine = create_async_engine(pg_uri.replace("postgresql://", "postgresql+psycopg://", 1))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        for table in ("items", "scan_runs", "pending_scans", "import_connections", "libraries"):
            await conn.execute(text(f"DELETE FROM {table}"))
    monkeypatch.setattr(db_mod, "SessionLocal", maker)
    monkeypatch.setattr(pending_scans, "SessionLocal", maker)
    get_settings.cache_clear()
    monkeypatch.setattr(get_settings(), "auth_enabled", False)
    scheduled: list[int] = []
    scans: list[tuple] = []

    async def schedule(seconds=15):
        scheduled.append(seconds)

    async def defer_scan(library_id, *, rel_path=None, force=False, gone=False):
        scans.append((rel_path, gone))
        return 1

    monkeypatch.setattr(api, "schedule", schedule)
    monkeypatch.setattr(pending_scans, "schedule", schedule)
    monkeypatch.setattr(pending_scans, "defer_scan", defer_scan)
    app = create_app()

    async def _sess():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _sess
    root = tmp_path / "media"
    (root / "TV" / "Show (2020)" / "Season 1").mkdir(parents=True)
    async with maker() as s:
        lib = Library(name="media", root_path=str(root))
        s.add(lib)
        await s.commit()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        yield SimpleNamespace(
            c=c, maker=maker, root=root, lib=lib, scans=scans, scheduled=scheduled,
            run=pending_scans.run_pending_scans,
        )
    await engine.dispose()


async def _connect(env, mappings=()):
    body = {"name": "Sonarr", "mappings": list(mappings)}
    made = (await env.c.post("/api/v1/import-connections", json=body)).json()

    async def send(message, key=made["key"], **kw):
        basic = base64.b64encode(f"filearr:{key}".encode()).decode()
        headers = kw.pop("headers", {"Authorization": f"Basic {basic}"})
        return await env.c.post(made["hook_path"], json=message, headers=headers)

    return made, send


async def _pending(env):
    async with env.maker() as s:
        return {
            r.rel_path: r for r in (await s.execute(select(PendingScan))).scalars()
        }


async def _due_now(env):
    async with env.maker() as s:
        await s.execute(update(PendingScan).values(due_at=datetime.now(UTC) - timedelta(seconds=1)))
        await s.commit()


DOWNLOAD = {
    "eventType": "Download", "instanceName": "Sonarr", "series": SERIES,
    "episodeFile": _file("Season 1/e1.mkv"),
}


@pytest.mark.asyncio
async def test_only_the_key_opens_the_address(env):
    made, send = await _connect(env)
    assert (await send(DOWNLOAD, key="wrong")).status_code == 401
    assert (await send(DOWNLOAD, headers={})).status_code == 401
    other = made["hook_path"].rsplit("/", 1)[0] + f"/{uuid.uuid4()}"
    assert (await env.c.post(other, json={})).status_code == 401
    for headers in ({"Authorization": f"Bearer {made['key']}"}, {"X-Api-Key": made["key"]}):
        assert (await send({"eventType": "Test"}, headers=headers)).status_code == 200
    # The key is shown once, and stored hashed.
    listed = (await env.c.get("/api/v1/import-connections")).json()
    assert "key" not in listed[0] and listed[0]["last_event"] == "Test"
    new = (await env.c.post(f"/api/v1/import-connections/{made['id']}/key")).json()["key"]
    assert (await send({"eventType": "Test"})).status_code == 401
    assert (await send({"eventType": "Test"}, key=new)).status_code == 200
    await env.c.patch(f"/api/v1/import-connections/{made['id']}", json={"enabled": False})
    assert (await send({"eventType": "Test"}, key=new)).status_code == 403


@pytest.mark.asyncio
async def test_the_key_is_no_key_for_the_rest_of_the_api(env, monkeypatch):
    from filearr.config import get_settings

    made, _ = await _connect(env)
    monkeypatch.setattr(get_settings(), "auth_enabled", True)
    headers = {"Authorization": f"Bearer {made['key']}"}
    for path in ("/api/v1/libraries", "/api/v1/import-connections", "/api/v1/search"):
        assert (await env.c.get(path, headers=headers)).status_code == 401


@pytest.mark.asyncio
async def test_bad_messages_are_refused(env):
    made, _ = await _connect(env)
    h = {"X-Api-Key": made["key"]}
    for content, code in ((b"nope", 422), (b"[1]", 422), (b"[" * 200_000, 422),
                          (b" " * (4 * 1024 * 1024 + 1), 413)):
        r = await env.c.post(made["hook_path"], content=content, headers=h)
        assert r.status_code == code


@pytest.mark.asyncio
async def test_an_unknown_folder_is_listed_with_a_suggestion_and_scanned_once_assigned(env):
    made, send = await _connect(env)
    r = (await send(DOWNLOAD)).json()
    assert r == {"event": "Download", "folders": 0, "unmatched": 1}
    await send(DOWNLOAD)
    c = (await env.c.get("/api/v1/import-connections")).json()[0]
    assert len(c["unmatched"]) == 1 and env.scheduled == []
    want = {"path": "/tv", "library_id": str(env.lib.id), "folder": "TV"}
    assert c["unmatched"][0]["suggestion"] == want
    url = f"/api/v1/import-connections/{made['id']}"
    c = (await env.c.patch(url, json={"mappings": [want]})).json()
    assert c["unmatched"] == [] and env.scheduled == [15]
    row = (await _pending(env))["TV/Show (2020)/Season 1"]
    assert row.awaiting == "TV/Show (2020)/Season 1/e1.mkv"


@pytest.mark.asyncio
async def test_assignments_must_be_a_library_we_scan(env):
    for bad in (
        {"path": "/tv", "library_id": str(uuid.uuid4())},
        {"path": "tv", "library_id": str(env.lib.id)},
        {"path": "/tv", "library_id": str(env.lib.id), "folder": "../x"},
    ):
        r = await env.c.post("/api/v1/import-connections", json={"name": "x", "mappings": [bad]})
        assert r.status_code == 422, bad
    await _connect(env)
    again = await env.c.post("/api/v1/import-connections", json={"name": "Sonarr"})
    assert again.status_code == 409


# ------------------------------------------------------------------ the waiting list
@pytest.fixture
async def mapped(env):
    _, send = await _connect(
        env, [{"path": "/tv", "library_id": str(env.lib.id), "folder": "TV"}]
    )
    env.send = send
    env.season = env.root / "TV" / "Show (2020)" / "Season 1"
    return env


@pytest.mark.asyncio
async def test_many_messages_one_scan_and_one_more_for_a_late_one(mapped):
    for i in range(5):
        (mapped.season / f"e{i}.mkv").write_bytes(b"x")
        await mapped.send({**DOWNLOAD, "episodeFile": _file(f"Season 1/e{i}.mkv")})
    assert await mapped.run() == 0  # still collecting
    assert mapped.scheduled[-1] == 15
    await _due_now(mapped)
    assert await mapped.run() == 1
    assert mapped.scans == [("TV/Show (2020)/Season 1", False)]
    assert await _pending(mapped) == {}
    async with mapped.maker() as s:  # that scan is running now
        s.add(ScanRun(library_id=mapped.lib.id, rel_path="TV/Show (2020)/Season 1"))
        await s.commit()
    await mapped.send(DOWNLOAD)
    (mapped.season / "e1.mkv").write_bytes(b"x")
    await _due_now(mapped)
    assert await mapped.run() == 0  # waits for it instead of getting lost
    async with mapped.maker() as s:
        await s.execute(update(ScanRun).values(status="finished"))
        await s.commit()
    await _due_now(mapped)
    assert await mapped.run() == 1 and len(mapped.scans) == 2


@pytest.mark.asyncio
async def test_waits_for_a_file_the_mount_does_not_show_but_not_forever(mapped):
    from filearr.tasks.pending_scans import FILE_WAITS

    await mapped.send(DOWNLOAD)
    for _ in FILE_WAITS:
        await _due_now(mapped)
        assert await mapped.run() == 0
    await _due_now(mapped)
    assert await mapped.run() == 1


@pytest.mark.asyncio
async def test_a_folder_inside_another_is_covered_by_it(mapped):
    await mapped.send({"eventType": "SeriesDelete", "series": SERIES, "deletedFiles": True})
    await mapped.send({"eventType": "EpisodeFileDelete", "series": SERIES,
                       "episodeFile": _file("Season 1/e1.mkv")})
    await _due_now(mapped)
    assert await mapped.run() == 1
    assert mapped.scans == [("TV/Show (2020)", True)] and await _pending(mapped) == {}


@pytest.mark.asyncio
async def test_maintenance_mode_keeps_the_list(mapped, monkeypatch):
    from filearr import maintmode

    async def active():
        return True

    monkeypatch.setattr(maintmode, "is_active_standalone", active)
    await mapped.send(DOWNLOAD)
    await _due_now(mapped)
    assert await mapped.run() == 0
    assert len(await _pending(mapped)) == 1 and mapped.scheduled[-1] == 60


# ------------------------------------------------------------------ other tools
@pytest.mark.asyncio
async def test_a_plain_request_as_json_or_as_a_form(mapped):
    made = (await mapped.c.get("/api/v1/import-connections")).json()[0]
    new = await mapped.c.post(f"/api/v1/import-connections/{made['id']}/key")
    h = {"X-Api-Key": new.json()["key"]}
    url = made["hook_path"]
    film = mapped.root / "TV" / "A & B é.mkv"
    film.write_bytes(b"x")
    r = await mapped.c.post(url, data={"path": "/tv/A & B é.mkv"}, headers=h)
    assert r.json() == {"event": "Scan request", "folders": 1, "unmatched": 0}
    # What ``curl -d '{...}'`` sends: JSON that is called a form.
    form = {**h, "Content-Type": "application/x-www-form-urlencoded"}
    r = await mapped.c.post(url, content=b'{"path": "/tv/Show (2020)"}', headers=form)
    assert r.json()["folders"] == 1
    r = await mapped.c.post(url, data={"path": "/tv/Old", "deleted": "true"}, headers=h)
    assert r.json()["folders"] == 1
    for content in (b"file=/tv/x", b"path=x", b"\xff", b""):
        r = await mapped.c.post(url, content=content, headers=form)
        assert r.status_code == 422, content
    await _due_now(mapped)
    assert await mapped.run() == 3
    assert mapped.scans == [
        ("TV/A & B é.mkv", False), ("TV/Old", True), ("TV/Show (2020)", False),
    ]


@pytest.mark.asyncio
async def test_a_file_in_an_unknown_folder_gets_a_suggestion(env):
    _, send = await _connect(env)
    r = await send({"path": "/tv/Show (2020)/Season 1/e1.mkv"})
    assert r.json()["unmatched"] == 1
    c = (await env.c.get("/api/v1/import-connections")).json()[0]
    assert c["unmatched"][0]["suggestion"] == {
        "path": "/tv", "library_id": str(env.lib.id), "folder": "TV",
    }


@pytest.mark.asyncio
async def test_a_scan_of_one_file(session, tmp_path):  # noqa: F811
    root = tmp_path / "lib"
    _write(root / "old.mkv", b"o" * 50)
    lib = await _mk_library(session, root, "hook-one-file")
    lib_id = lib.id
    await _run_scan(session, lib)
    _write(root / "new.mkv", b"n" * 50)
    _write(root / "other.mkv", b"m" * 60)  # not named: left for the next scan
    async with _scoped("new.mkv"):
        assert (await _run_scan(session, lib))["new"] == 1
    (root / "old.mkv").unlink()
    async with _scoped("old.mkv", gone=True):
        await _run_scan(session, lib)
    assert await _states(session, lib_id) == {
        "old.mkv": ItemStatus.missing, "new.mkv": ItemStatus.active,
    }


# ------------------------------------------------------------------ the scan itself
@asynccontextmanager
async def _scoped(scope, gone=False):
    """Run the next scans of this block for one folder."""
    from filearr.tasks import scan as scan_mod

    real = scan_mod._scan_body

    async def body(s, lib, run, **kw):
        return await real(s, lib, run, scope_rel=scope, gone=gone)

    scan_mod._scan_body = body
    try:
        yield
    finally:
        scan_mod._scan_body = real


async def _states(s, lib_id):
    rows = await s.execute(select(Item.rel_path, Item.status).where(Item.library_id == lib_id))
    return {p: st for p, st in rows}


@pytest.mark.asyncio
async def test_a_folder_scan_finds_new_files_and_leaves_the_rest_alone(session, tmp_path):  # noqa: F811
    root = tmp_path / "lib"
    for n in ("A/1.mkv", "A_x/1.mkv", "B/1.mkv"):
        _write(root / n, n.encode() * 40)
    lib = await _mk_library(session, root, "hook-scope")
    lib_id = lib.id
    await _run_scan(session, lib)
    _write(root / "A" / "2.mkv", b"new" * 50)
    _write(root / "A" / "2.nfo", b"<movie><title>Two</title></movie>")
    (root / "A" / "1.mkv").unlink()
    (root / "B" / "1.mkv").unlink()  # outside: not looked at
    async with _scoped("A"):
        stats = await _run_scan(session, lib)
    assert (stats["new"], stats["missing"]) == (2, 1)
    assert await _states(session, lib_id) == {
        "A/1.mkv": ItemStatus.missing, "A/2.mkv": ItemStatus.active,
        "A/2.nfo": ItemStatus.active, "A_x/1.mkv": ItemStatus.active,
        "B/1.mkv": ItemStatus.active,
    }
    linked = await session.execute(select(Item.sidecar_of).where(Item.filename == "2.nfo"))
    assert linked.scalar_one() is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(("gone", "empty_root"), [(True, False), (False, False), (True, True)])
async def test_a_deleted_folder(session, tmp_path, gone, empty_root):  # noqa: F811
    """Marked missing only if someone said it was deleted and the mount is alive."""
    root = tmp_path / "lib"
    _write(root / "A" / "S1" / "1.mkv", b"a" * 50)
    _write(root / "B" / "1.mkv", b"b" * 50)
    lib = await _mk_library(session, root, f"hook-gone-{gone}-{empty_root}")
    lib_id = lib.id
    await _run_scan(session, lib)
    shutil.rmtree(root / "A")
    if empty_root:
        shutil.rmtree(root / "B")
    async with _scoped("A/S1", gone):
        await _run_scan(session, lib)
    want = ItemStatus.missing if gone and not empty_root else ItemStatus.active
    states = await _states(session, lib_id)
    assert states == {"A/S1/1.mkv": want, "B/1.mkv": ItemStatus.active}


@pytest.mark.asyncio
async def test_two_scans_that_find_the_same_file_do_not_fail(session, tmp_path, monkeypatch):  # noqa: F811
    from filearr.tasks import scan as scan_mod

    root = tmp_path / "lib"
    _write(root / "old.mkv", b"o" * 50)
    lib = await _mk_library(session, root, "hook-twice")
    lib_id = lib.id
    await _run_scan(session, lib)
    _write(root / "new.mkv", b"n" * 50)
    _write(root / "also.mkv", b"m" * 60)
    real = scan_mod.taxonomy.load

    async def load(s):  # after this scan read its list, before it walks
        await s.execute(
            text(
                "INSERT INTO items (library_id, path, rel_path, filename, size, mtime)"
                " VALUES (:l, 'x', 'new.mkv', 'new.mkv', 1, now())"
            ),
            {"l": str(lib_id)},
        )
        return await real(s)

    monkeypatch.setattr(scan_mod.taxonomy, "load", load)
    stats = await _run_scan(session, lib)
    assert stats["new"] == 1
    assert set(await _states(session, lib_id)) == {"old.mkv", "new.mkv", "also.mkv"}


def test_the_key_hash_is_all_that_is_stored():
    assert {"key", "secret"}.isdisjoint(ImportConnection.__table__.columns.keys())

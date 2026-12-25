"""UI-T12 — folder-browse tree endpoint + share_prefix API round-trip.

GET /api/v1/libraries/{id}/tree?path=&limit=&offset= (read scope):
  * folders  = distinct next path segment among nested items (with subtree count),
  * items    = rows whose rel_path dirname == path exactly,
  * sidecars + trashed tombstones excluded from both,
  * path traversal / absolute / drive input rejected 422,
  * items paginated (limit default 100, capped 500), folders capped 500,
  * LIKE metacharacters (% _) in a path segment are escaped (no wildcarding),
  * empty root returns empty listings.

Plus: share_prefix survives create (POST) / read (GET) / update (PATCH).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

BACKEND_DIR = Path(__file__).resolve().parent.parent
BASE = "/api/v1/libraries"


def _psycopg3(uri: str) -> str:
    return uri.replace("postgresql://", "postgresql+psycopg://", 1)


@pytest.fixture
async def wired(pg_uri, monkeypatch):
    from alembic.config import Config

    from alembic import command
    from filearr import db as db_mod
    from filearr.config import get_settings
    from filearr.db import get_session
    from filearr.main import create_app

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    command.upgrade(cfg, "head")
    engine = create_async_engine(_psycopg3(pg_uri))
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM items"))
        await conn.execute(text("DELETE FROM scan_runs"))
        await conn.execute(text("DELETE FROM libraries"))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", maker)

    get_settings.cache_clear()
    monkeypatch.setattr(get_settings(), "auth_enabled", False)
    app = create_app()

    async def _test_session():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _test_session
    yield {"app": app, "maker": maker, "engine": engine}
    app.dependency_overrides.clear()
    await engine.dispose()


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def _mk_lib(maker, name="Lib", **kw):
    from filearr.models import Library

    async with maker() as s:
        lib = Library(name=name, root_path="/d", **kw)
        s.add(lib)
        await s.commit()
        return str(lib.id)


async def _mk_item(maker, library_id, rel_path, *, status="active",
                   sidecar_of=None, title=None, year=None):
    from filearr.file_groups import detect_category, detect_group
    from filearr.models import Item

    async with maker() as s:
        item = Item(
            library_id=library_id,
            file_category=detect_category(rel_path),
            file_group=detect_group(rel_path),
            status=status,
            path=f"/d/{rel_path}",
            rel_path=rel_path,
            filename=rel_path.rsplit("/", 1)[-1],
            extension=rel_path.rsplit(".", 1)[-1] if "." in rel_path else None,
            size=1,
            mtime=datetime.now(UTC),
            title=title,
            year=year,
            sidecar_of=sidecar_of,
            metadata_={},
        )
        s.add(item)
        await s.commit()
        return str(item.id)


async def _tree(app, lib, path="", **q):
    async with _client(app) as c:
        params = {"path": path, **q}
        return await c.get(f"{BASE}/{lib}/tree", params=params)


# --------------------------------------------------------------------------- #
# share_prefix round-trip                                                     #
# --------------------------------------------------------------------------- #
async def test_share_prefix_create_read_update(wired):
    async with _client(wired["app"]) as c:
        r = await c.post(
            BASE,
            json={"name": "Shared", "root_path": "/d", "share_prefix": "\\\\tower\\media"},
        )
        assert r.status_code == 201, r.text
        assert r.json()["share_prefix"] == "\\\\tower\\media"
        lib_id = r.json()["id"]

        g = await c.get(BASE)
        assert g.status_code == 200
        got = next(x for x in g.json() if x["id"] == lib_id)
        assert got["share_prefix"] == "\\\\tower\\media"

        p = await c.patch(f"{BASE}/{lib_id}", json={"share_prefix": "smb://tower/media"})
        assert p.status_code == 200, p.text
        assert p.json()["share_prefix"] == "smb://tower/media"

        # clearing it back to null
        p2 = await c.patch(f"{BASE}/{lib_id}", json={"share_prefix": None})
        assert p2.status_code == 200
        assert p2.json()["share_prefix"] is None


# --------------------------------------------------------------------------- #
# tree listing                                                                #
# --------------------------------------------------------------------------- #
@pytest.fixture
async def tree_lib(wired):
    maker = wired["maker"]
    lib = await _mk_lib(maker, "Media")
    # top-level file
    await _mk_item(maker, lib, "readme.txt")
    # Movies subtree with a sidecar and a trashed sibling
    vid = await _mk_item(maker, lib, "Movies/Arcane (2021)/Arcane.mp4", title="Arcane", year=2021)
    await _mk_item(maker, lib, "Movies/Arcane (2021)/Arcane.nfo", sidecar_of=vid)
    await _mk_item(maker, lib, "Movies/Dune/Dune.mp4", title="Dune")
    await _mk_item(maker, lib, "Movies/old.mp4", status="trashed")
    # a second top-level folder
    await _mk_item(maker, lib, "Music/song.mp3")
    # LIKE-metacharacter folders (escaping)
    await _mk_item(maker, lib, "Weird%Folder/a.mp4")
    await _mk_item(maker, lib, "WeirdXXXFolder/other.mp4")
    await _mk_item(maker, lib, "Under_score/b.mp4")
    await _mk_item(maker, lib, "UnderXscore/c.mp4")
    # pagination folder
    for i in range(5):
        await _mk_item(maker, lib, f"Bulk/f{i}.mp4")
    return {"app": wired["app"], "lib": lib}


async def test_root_listing_folders_and_top_level_items(tree_lib):
    r = await _tree(tree_lib["app"], tree_lib["lib"], "")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["path"] == ""
    assert body["library_name"] == "Media"
    names = {f["name"]: f["item_count"] for f in body["folders"]}
    # every top-level folder present
    assert {"Movies", "Music", "Weird%Folder", "WeirdXXXFolder",
            "Under_score", "UnderXscore", "Bulk"} <= set(names)
    # Movies subtree: Arcane.mp4 + Dune.mp4 (nfo sidecar + trashed old.mp4 excluded)
    assert names["Movies"] == 2
    assert names["Bulk"] == 5
    # only the top-level file is an item at the root
    item_names = {i["filename"] for i in body["items"]}
    assert item_names == {"readme.txt"}
    assert body["total_items"] == 1


async def test_nested_dir_items_are_exact_dir_only(tree_lib):
    r = await _tree(tree_lib["app"], tree_lib["lib"], "Movies/Arcane (2021)")
    assert r.status_code == 200
    body = r.json()
    # the sidecar (.nfo) is excluded; only the primary mp4 is listed
    assert [i["filename"] for i in body["items"]] == ["Arcane.mp4"]
    assert body["items"][0]["title"] == "Arcane"
    assert body["items"][0]["year"] == 2021
    assert body["folders"] == []
    assert body["total_items"] == 1


async def test_intermediate_dir_has_folders_no_items(tree_lib):
    r = await _tree(tree_lib["app"], tree_lib["lib"], "Movies")
    assert r.status_code == 200
    body = r.json()
    names = {f["name"]: f["item_count"] for f in body["folders"]}
    assert names == {"Arcane (2021)": 1, "Dune": 1}
    # old.mp4 is trashed -> no direct items
    assert body["items"] == []
    assert body["total_items"] == 0


async def test_like_metacharacters_do_not_wildcard(tree_lib):
    # Browsing "Weird%Folder" must NOT also match "WeirdXXXFolder".
    r = await _tree(tree_lib["app"], tree_lib["lib"], "Weird%Folder")
    assert r.status_code == 200
    body = r.json()
    assert [i["filename"] for i in body["items"]] == ["a.mp4"]
    assert body["total_items"] == 1
    # Same for the '_' single-char wildcard.
    r2 = await _tree(tree_lib["app"], tree_lib["lib"], "Under_score")
    assert [i["filename"] for i in r2.json()["items"]] == ["b.mp4"]
    assert r2.json()["total_items"] == 1


async def test_pagination(tree_lib):
    first = await _tree(tree_lib["app"], tree_lib["lib"], "Bulk", limit=2, offset=0)
    assert first.status_code == 200
    b1 = first.json()
    assert len(b1["items"]) == 2
    assert b1["total_items"] == 5
    assert [i["filename"] for i in b1["items"]] == ["f0.mp4", "f1.mp4"]
    last = await _tree(tree_lib["app"], tree_lib["lib"], "Bulk", limit=2, offset=4)
    b2 = last.json()
    assert [i["filename"] for i in b2["items"]] == ["f4.mp4"]
    assert b2["total_items"] == 5


async def test_empty_root(wired):
    lib = await _mk_lib(wired["maker"], "Empty")
    r = await _tree(wired["app"], lib, "")
    assert r.status_code == 200
    body = r.json()
    assert body["folders"] == []
    assert body["items"] == []
    assert body["total_items"] == 0


async def test_unknown_library_404(wired):
    r = await _tree(wired["app"], "00000000-0000-0000-0000-000000000000", "")
    assert r.status_code == 404


@pytest.mark.parametrize("bad", ["../etc", "a/../b", "/abs", "\\\\unc\\x", "C:/x", "a/./b"])
async def test_path_traversal_rejected_422(tree_lib, bad):
    r = await _tree(tree_lib["app"], tree_lib["lib"], bad)
    assert r.status_code == 422, (bad, r.status_code)


async def test_folder_pagination_beyond_cap(tree_lib, monkeypatch):
    """Directories with more subfolders than the per-page cap paginate via
    folders_offset/folders_total (live bug: >500 shows truncated at 'S')."""
    import filearr.api.libraries as lib_mod

    monkeypatch.setattr(lib_mod, "_TREE_FOLDER_CAP", 2)
    app, lib = tree_lib["app"], tree_lib["lib"]

    r = await _tree(app, lib, "")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["folders"]) == 2
    total = body["folders_total"]
    assert total > 2

    seen = [f["name"] for f in body["folders"]]
    off = 2
    while len(seen) < total:
        page = (await _tree(app, lib, "", folders_offset=off)).json()
        assert page["folders_offset"] == off
        got = [f["name"] for f in page["folders"]]
        assert got, "empty page before folders_total reached"
        seen += got
        off += len(got)
    assert len(seen) == total == len(set(seen))
    assert seen == sorted(seen)


# --------------------------------------------------------------------------- #
# Jump-scan listing (filearr/folders.py)                                      #
# --------------------------------------------------------------------------- #
async def test_folder_names_that_sort_around_the_separator(wired):
    """'-' and '.' sort before '/', '0' after it: names sharing a prefix must each
    be found once, with only their own files counted."""
    lib = await _mk_lib(wired["maker"])
    async with wired["engine"].begin() as conn:
        for i, rel in enumerate([
            "a/1.jpg", "a/b/2.jpg", "a-b/3.jpg", "a.b/4.jpg", "a0/5.jpg", "a b/6.jpg",
            "ab/7.jpg", "a", "Ünï/8.jpg", "z/9.jpg", "%/10.jpg", "_/11.jpg",
        ]):
            await conn.execute(
                text(
                    "INSERT INTO items (library_id, path, rel_path, filename, size, mtime)"
                    " VALUES (:l, :r, :r, :f, 1, now())"
                ),
                {"l": lib, "r": rel, "f": rel.rsplit("/", 1)[-1] + str(i)},
            )
    async with _client(wired["app"]) as c:
        body = (await c.get(f"{BASE}/{lib}/tree")).json()
        assert {f["name"]: f["item_count"] for f in body["folders"]} == {
            "a": 2, "a-b": 1, "a.b": 1, "a0": 1, "a b": 1, "ab": 1, "Ünï": 1, "z": 1,
            "%": 1, "_": 1,
        }
        assert body["folders_total"] == 10
        assert [i["rel_path"] for i in body["items"]] == ["a"]
        sub = (await c.get(f"{BASE}/{lib}/tree", params={"path": "a"})).json()
        assert [f["name"] for f in sub["folders"]] == ["b"]
        assert [i["rel_path"] for i in sub["items"]] == ["a/1.jpg"]
        # A page past the end still reports how many folders there are.
        far = (await c.get(f"{BASE}/{lib}/tree", params={"folders_offset": 50})).json()
        assert far["folders"] == [] and far["folders_total"] == 10


async def test_folder_queries_use_their_indexes(wired):
    """The index texts and the query texts must match, or every click reads the table."""
    from filearr import folders

    lib = await _mk_lib(wired["maker"])
    async with wired["engine"].begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO items (library_id, path, rel_path, filename, size, mtime)"
                " SELECT :l, g::text, (g % 50) || '/' || g, g::text, 1, now()"
                " FROM generate_series(1, 5000) g"
            ),
            {"l": lib},
        )
        await conn.execute(text("ANALYZE items"))
        plan = "\n".join(
            r[0]
            for r in await conn.execute(
                text(
                    f"EXPLAIN SELECT id FROM items WHERE library_id = :l AND {folders.BROWSABLE}"
                    f" AND {folders.FOLDER_OF} = '7/' ORDER BY filename LIMIT 10"
                ),
                {"l": lib},
            )
        )
        assert "ix_items_folder_files" in plan and "Sort" not in plan
        plan = "\n".join(
            r[0]
            for r in await conn.execute(
                text(
                    f"EXPLAIN SELECT rel_path FROM items WHERE library_id = :l"
                    f" AND {folders.BROWSABLE} AND rel_path ~>=~ '7/'"
                    " ORDER BY rel_path USING ~<~ LIMIT 1"
                ),
                {"l": lib},
            )
        )
        # Either path index will do for one probe; reading the table will not.
        assert "rel_path ~>=~" in plan and "Index Cond" in plan and "Sort" not in plan


async def test_folder_copies_endpoint(tree_lib):
    url = f"{BASE}/{tree_lib['lib']}/folder-copies"
    async with _client(tree_lib["app"]) as c:
        r = await c.get(url, params={"path": "Movies"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["files"] == body["copied"] + body["only_here"] + body["not_compared"] > 0
        assert (await c.get(url, params={"path": "../x"})).status_code == 422
        assert (await c.get(f"{BASE}/{uuid.uuid4()}/folder-copies")).status_code == 404


async def test_missing_files_are_marked_and_counted(wired):
    lib = await _mk_lib(wired["maker"])
    for path, status in (
        ("TV/a.mkv", "active"), ("TV/gone.mkv", "missing"), ("TV/S1/gone2.mkv", "missing"),
        ("Old/gone3.mkv", "missing"), ("Old/deep/gone4.mkv", "missing"), ("Oldest/b.mkv", "active"),
    ):
        await _mk_item(wired["maker"], lib, path, status=status)
    root = (await _tree(wired["app"], lib)).json()
    assert [(f["name"], f["item_count"], f["missing_count"]) for f in root["folders"]] == [
        ("Old", 2, 2), ("Oldest", 1, 0), ("TV", 3, 2),
    ]
    assert root["missing_items"] == 0
    tv = (await _tree(wired["app"], lib, "TV")).json()
    assert [(i["filename"], i["status"]) for i in tv["items"]] == [
        ("a.mkv", "active"), ("gone.mkv", "missing"),
    ]
    assert tv["items"][0]["mtime"]
    assert (tv["total_items"], tv["missing_items"]) == (2, 1)


async def test_counting_missing_files_reads_the_small_index(wired):
    from filearr import folders

    lib = await _mk_lib(wired["maker"])
    async with wired["engine"].begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO items (library_id, path, rel_path, filename, size, mtime, status)"
                " SELECT :l, g::text, (g % 50) || '/' || g, g::text, 1, now(),"
                " (CASE WHEN g % 100 = 0 THEN 'missing' ELSE 'active' END)::item_status"
                " FROM generate_series(1, 5000) g"
            ),
            {"l": lib},
        )
        await conn.execute(text("ANALYZE items"))
        plan = "\n".join(
            r[0]
            for r in await conn.execute(
                text(
                    f"EXPLAIN SELECT count(*) FROM items WHERE library_id = :l"
                    f" AND {folders.MISSING} AND rel_path ~>=~ '7/' AND rel_path ~<~ '70'"
                ),
                {"l": lib},
            )
        )
        assert "ix_items_missing_path" in plan, plan


@pytest.mark.parametrize("name", ["Trip ", " Trip", "a\\b", "A: Film", "50% off", "it's"])
async def test_a_folder_is_opened_by_its_exact_name(wired, name):
    lib = await _mk_lib(wired["maker"])
    await _mk_item(wired["maker"], lib, f"{name}/right.mkv")
    await _mk_item(wired["maker"], lib, "Trip/wrong.mkv")
    await _mk_item(wired["maker"], lib, "a/b/wrong.mkv")
    r = await _tree(wired["app"], lib, name)
    assert r.status_code == 200, r.text
    assert [i["filename"] for i in r.json()["items"]] == ["right.mkv"]

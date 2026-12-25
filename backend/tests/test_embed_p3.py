"""P3-T8/T9 — local embedder pipeline, hybrid search wiring, and /similar.

The embedding ENGINE (fastembed/ONNX) is never imported: ``embed_texts`` is
monkeypatched everywhere so the model libs stay out of the test process (they are
lazy-loaded in production and deliberately absent from the sandbox). Coverage:

* pure text builder shape (filename + title + a/a/a + tags + 512-char body);
* ``build_doc`` attaches ``_vectors`` ONLY for a current-fingerprint embedding and
  omits it on drift or when semantic search is off;
* ``_apply_settings`` registers the userProvided embedder iff semantic is enabled;
* the embed task stores vector+fp and re-syncs; disabled => no-op;
* the backfill caps per run and skips already-current items;
* /search passes hybrid+vector through only when enabled and ratio>0 (validated);
* /similar shapes hits (self excluded) and 409s when disabled/unembedded;
* the /stats semantic snapshot counts embedded/pending/drift.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from sqlalchemy import select

from filearr import search as search_mod
from filearr import vectors
from filearr.config import get_settings
from filearr.embed import (
    EMBEDDING_KEY,
    FINGERPRINT_KEY,
    EmbedderConfig,
    embed_source_from_item,
    embed_text_for_item,
    embed_texts,
    embedder_fingerprint,
    strip_embedding,
)
from filearr.models import Item, ItemEmbedding, ItemStatus

DIM = 384
VEC = [0.01 * i for i in range(DIM)]


def _item(**over):
    base = dict(
        id=uuid.uuid4(),
        library_id=uuid.uuid4(),
        file_category="document", file_group="document-text",
        path="/data/a.pdf",
        rel_path="a.pdf",
        filename="a.pdf",
        extension="pdf",
        size=1,
        mtime=datetime.now(UTC),
        metadata_={},
        user_metadata={},
        external_ids={},
        tags=[],
        status=ItemStatus.active,
        title="A Title",
    )
    base.update(over)
    return Item(**base)


# --------------------------------------------------------------- text builder
def test_embed_text_for_item_shape():
    doc = {
        "filename": "song.flac",
        "title": "My Song",
        "artist": "The Artist",
        "album": "The Album",
        "author": None,
        "tags": ["live", "1999"],
        "body_text": "x" * 1000,
    }
    text = embed_text_for_item(doc)
    assert text.startswith("song.flac My Song The Artist The Album")
    assert "live" in text and "1999" in text
    # body is capped at 512 chars (plus the leading fields)
    assert text.count("x") == 512


def test_embed_source_from_item_uses_effective_metadata():
    it = _item(metadata_={"artist": "X", "body_text": "hello"}, tags=["t"])
    src = embed_source_from_item(it)
    assert src["artist"] == "X"
    assert src["body_text"] == "hello"
    assert src["tags"] == ["t"]
    assert embed_text_for_item(src)  # non-empty


def test_embed_source_prefers_ocr_when_no_body():
    it = _item(metadata_={"ocr_text": "scanned words"})
    assert embed_source_from_item(it)["body_text"] == "scanned words"


def test_strip_embedding_removes_internal_keys():
    meta = {"title": "t", EMBEDDING_KEY: VEC, FINGERPRINT_KEY: "fp"}
    out = strip_embedding(meta)
    assert out == {"title": "t"}
    # non-mutating + no-op when absent
    assert EMBEDDING_KEY in meta
    assert strip_embedding({"a": 1}) == {"a": 1}


# ----------------------------------------------- FIX-7 ONNX engine internals
def test_cls_pool_normalize_exact():
    import numpy as np

    from filearr.embed import _cls_pool_normalize

    # batch=2, seq=3, dim=2. BGE pools the CLS token (index 0); trailing tokens
    # are decoys that must be ignored. Then L2-normalize each row.
    mo = np.array(
        [
            [[3.0, 4.0], [99.0, 99.0], [-1.0, -1.0]],  # CLS [3,4] -> [0.6, 0.8]
            [[0.0, 2.0], [7.0, 7.0], [0.0, 0.0]],  # CLS [0,2] -> [0.0, 1.0]
        ],
        dtype=np.float32,
    )
    out = _cls_pool_normalize(mo)
    assert np.allclose(out, [[0.6, 0.8], [0.0, 1.0]], atol=1e-6)


def test_cls_pool_normalize_2d_passthrough():
    import numpy as np

    from filearr.embed import _cls_pool_normalize

    out = _cls_pool_normalize(np.array([[3.0, 4.0]], dtype=np.float32))
    assert np.allclose(out, [[0.6, 0.8]], atol=1e-6)


def test_cls_pool_normalize_bad_shape():
    import numpy as np
    import pytest as _pytest

    from filearr.embed import _cls_pool_normalize

    with _pytest.raises(ValueError):
        _cls_pool_normalize(np.zeros((2, 3, 4, 5), dtype=np.float32))


def _fake_engine(input_names):
    import numpy as np

    from filearr.embed import _Engine

    class _Tok:
        def encode_batch(self, texts):
            return [
                SimpleNamespace(ids=[1, 2, 3], attention_mask=[1, 1, 1]) for _ in texts
            ]

    class _Sess:
        def __init__(self):
            self.last = None

        def run(self, out_names, feed):
            self.last = feed
            n = feed["input_ids"].shape[0]
            # last_hidden_state (n, seq=3, dim=2); CLS token = [3, 4] every row.
            base = np.array([[[3.0, 4.0], [0.0, 0.0], [0.0, 0.0]]], dtype=np.float32)
            return [np.tile(base, (n, 1, 1))]

    sess = _Sess()
    return _Engine(session=sess, tokenizer=_Tok(), input_names=frozenset(input_names)), sess


def test_embed_batch_feeds_and_pools():
    import numpy as np

    from filearr.embed import _embed_batch

    eng, sess = _fake_engine({"input_ids", "attention_mask", "token_type_ids"})
    res = _embed_batch(eng, ["a", "b"])
    assert np.allclose(res, [[0.6, 0.8], [0.6, 0.8]], atol=1e-6)
    # token_type_ids injected as int64 zeros; attention_mask injected; ids int64
    assert np.all(sess.last["token_type_ids"] == 0)
    assert sess.last["token_type_ids"].dtype == np.int64
    assert sess.last["input_ids"].dtype == np.int64
    assert "attention_mask" in sess.last


def test_embed_batch_omits_undeclared_inputs():
    from filearr.embed import _embed_batch

    eng, sess = _fake_engine({"input_ids"})
    _embed_batch(eng, ["x"])
    assert set(sess.last.keys()) == {"input_ids"}


def test_embed_texts_batches_via_fake_engine(monkeypatch):
    import filearr.embed as embed_mod

    eng, _ = _fake_engine({"input_ids", "attention_mask"})
    monkeypatch.setattr(embed_mod, "_load_engine", lambda cfg: eng)
    monkeypatch.setattr(get_settings(), "embed_batch", 1)  # force >1 chunk
    cfg = EmbedderConfig(model_id="m", dim=2)
    out = embed_texts(["a", "b", "c"], cfg)
    assert [row == pytest.approx([0.6, 0.8], abs=1e-6) for row in out] == [True] * 3
    assert len(out) == 3
    assert all(isinstance(x, float) for x in out[0])  # JSON-serialisable floats
    assert embed_texts([], cfg) == []  # empty short-circuits (no engine load)


# ------------------------------------------------ config repo/threads plumbing
def test_embedder_config_carries_repo_and_file(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "embed_model", "BAAI/bge-small-en-v1.5")
    monkeypatch.setattr(s, "embed_model_repo", "Qdrant/bge-small-en-v1.5-onnx-Q")
    monkeypatch.setattr(s, "embed_model_file", "model_optimized.onnx")
    cfg = s.embedder_config
    assert cfg.repo == "Qdrant/bge-small-en-v1.5-onnx-Q"
    assert cfg.model_file == "model_optimized.onnx"


def test_fingerprint_incorporates_repo_and_file():
    a = EmbedderConfig(model_id="m", dim=DIM, repo="r1", model_file="f")
    b = EmbedderConfig(model_id="m", dim=DIM, repo="r2", model_file="f")
    c = EmbedderConfig(model_id="m", dim=DIM, repo="r1", model_file="g")
    fps = {embedder_fingerprint(x) for x in (a, b, c)}
    assert len(fps) == 3  # repo change AND file change each shift the fingerprint


def test_settings_and_config_defaults_fingerprint_equal(monkeypatch):
    # A settings-derived config (default repo/file) and a hand-built config with
    # only model_id/dim/version must fingerprint identically -- the invariant the
    # build_doc/embed-task drift checks rely on.
    s = get_settings()
    monkeypatch.setattr(s, "embed_model", "m")
    monkeypatch.setattr(s, "embed_dim", DIM)
    monkeypatch.setattr(s, "embed_version", "1")
    hand = EmbedderConfig(model_id="m", dim=DIM, version="1")
    assert embedder_fingerprint(s.embedder_config) == embedder_fingerprint(hand)


# --------------------------------------------------- build_doc vector attach
def _enable_semantic(monkeypatch, enabled=True, dim=DIM):
    s = get_settings()
    monkeypatch.setattr(s, "semantic_enabled", enabled)
    monkeypatch.setattr(s, "embed_model", "m")
    monkeypatch.setattr(s, "embed_dim", dim)
    monkeypatch.setattr(s, "embed_version", "1")
    return EmbedderConfig(model_id="m", dim=dim, version="1")


def test_build_doc_attaches_the_vector_it_is_given(monkeypatch):
    _enable_semantic(monkeypatch)
    assert search_mod.build_doc(_item(), vector=VEC)["_vectors"] == {"default": VEC}


def test_build_doc_says_so_when_there_is_no_vector(monkeypatch):
    """The key MUST be present as an explicit null: Meili rejects a new document with no
    ``_vectors.default`` when a userProvided embedder is registered (live 2026-08-17)."""
    _enable_semantic(monkeypatch)
    assert search_mod.build_doc(_item(), vector=None)["_vectors"] == {"default": None}


def test_build_doc_does_not_guess(monkeypatch):
    _enable_semantic(monkeypatch)
    with pytest.raises(TypeError, match="vector"):
        search_mod.build_doc(_item())


def test_build_doc_omits_vector_when_disabled(monkeypatch):
    cfg = _enable_semantic(monkeypatch, enabled=False)
    fp = embedder_fingerprint(cfg)
    it = _item(metadata_={EMBEDDING_KEY: VEC, FINGERPRINT_KEY: fp})
    doc = search_mod.build_doc(it)
    assert "_vectors" not in doc


# -------------------------------------------------- embedder settings apply
@pytest.mark.asyncio
async def test_apply_embedder_settings_when_enabled(monkeypatch):
    _enable_semantic(monkeypatch)
    index = MagicMock()
    index.get_embedders = AsyncMock(return_value=None)  # none configured yet
    index.update_embedders = AsyncMock(return_value=SimpleNamespace(task_uid=1))
    await search_mod._apply_embedder_settings(index)
    index.update_embedders.assert_awaited_once()
    embedders = index.update_embedders.call_args.args[0]
    emb = embedders.embedders["default"]
    assert emb.source == "userProvided"
    assert emb.dimensions == DIM


@pytest.mark.asyncio
async def test_apply_embedder_settings_idempotent(monkeypatch):
    _enable_semantic(monkeypatch)
    index = MagicMock()
    existing = SimpleNamespace(
        embedders={"default": SimpleNamespace(dimensions=DIM)}
    )
    index.get_embedders = AsyncMock(return_value=existing)
    index.update_embedders = AsyncMock()
    await search_mod._apply_embedder_settings(index)
    index.update_embedders.assert_not_awaited()  # already matches -> no re-push


@pytest.mark.asyncio
async def test_apply_embedder_settings_skipped_when_disabled(monkeypatch):
    _enable_semantic(monkeypatch, enabled=False)
    index = MagicMock()
    index.get_embedders = AsyncMock()
    await search_mod._apply_embedder_settings(index)
    index.get_embedders.assert_not_awaited()


# ----------------------------------------------------------- /search hybrid
class _FakeSimIndex:
    def __init__(self, sink, hits, similar_hits):
        self._sink = sink
        self._hits = hits
        self._similar = similar_hits

    async def search(self, q, **kwargs):
        self._sink["q"] = q
        self._sink.update(kwargs)
        return SimpleNamespace(
            hits=self._hits,
            estimated_total_hits=len(self._hits),
            facet_distribution={},
            facet_stats={},
        )

    async def search_similar_documents(self, item_id, **kwargs):
        self._sink["similar_id"] = item_id
        self._sink.update(kwargs)
        return SimpleNamespace(hits=self._similar)


class _FakeClient:
    def __init__(self, sink, hits, similar_hits):
        self._a = _FakeSimIndex(sink, hits, similar_hits)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def index(self, name):
        return self._a


def _make_app(monkeypatch, *, enabled, hits=None, similar_hits=None):
    from filearr.main import create_app

    get_settings.cache_clear()
    s = get_settings()
    monkeypatch.setattr(s, "auth_enabled", False)
    monkeypatch.setattr(s, "semantic_enabled", enabled)
    monkeypatch.setattr(s, "embed_dim", DIM)
    monkeypatch.setattr(s, "embed_model", "m")
    sink: dict = {}
    fake = _FakeClient(sink, hits or [], similar_hits or [])
    monkeypatch.setattr("filearr.api.search.client", lambda: fake)
    monkeypatch.setattr("filearr.api.search.embed_query", lambda q, cfg=None: list(VEC))
    app = create_app()
    return httpx.ASGITransport(app=app), sink


@pytest.mark.asyncio
async def test_search_hybrid_passthrough_when_enabled(monkeypatch):
    transport, sink = _make_app(monkeypatch, enabled=True)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/v1/search?q=cats&semantic=0.6")
    assert r.status_code == 200, r.text
    assert sink["vector"] == list(VEC)
    assert sink["hybrid"].semantic_ratio == 0.6
    assert sink["hybrid"].embedder == "default"


@pytest.mark.asyncio
async def test_search_no_hybrid_when_ratio_zero(monkeypatch):
    transport, sink = _make_app(monkeypatch, enabled=True)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/v1/search?q=cats")
    assert r.status_code == 200, r.text
    assert sink["hybrid"] is None
    assert sink["vector"] is None


@pytest.mark.asyncio
async def test_search_no_hybrid_when_disabled(monkeypatch):
    transport, sink = _make_app(monkeypatch, enabled=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/v1/search?q=cats&semantic=0.9")
    assert r.status_code == 200, r.text
    assert sink["hybrid"] is None  # disabled server-side -> keyword only


@pytest.mark.asyncio
async def test_search_semantic_out_of_range_422(monkeypatch):
    transport, _ = _make_app(monkeypatch, enabled=True)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/v1/search?q=x&semantic=2")
    assert r.status_code == 422


def test_semantic_param_in_saved_search_vocab():
    # The saved-search vocabulary is derived from the /search signature; the new
    # param must auto-extend it (no second edit) so a saved bundle can carry it.
    from filearr.api.search import SEARCH_PARAM_NAMES

    assert "semantic" in SEARCH_PARAM_NAMES


# --------------------------------------------------------------- DB fixtures
@pytest.fixture(scope="module")
def pg(module_db):
    return module_db


@pytest.fixture
async def db(pg, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from filearr.models import Base

    uri = pg.get_uri().replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_async_engine(uri)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("filearr.db.SessionLocal", Session)
    yield Session
    await engine.dispose()


async def _mk_lib(Session):
    from filearr.models import Library

    async with Session() as s:
        lib = Library(name="L", root_path="/data/l")
        s.add(lib)
        await s.commit()
        return lib.id


async def _mk_item(Session, lib, rel, meta=None, status="active"):
    async with Session() as s:
        it = _item(
            library_id=lib,
            rel_path=rel,
            filename=rel,
            path=f"/data/l/{rel}",
            metadata_=meta or {},
            status=ItemStatus(status),
        )
        s.add(it)
        await s.commit()
        return str(it.id)


# ------------------------------------------------------------- embed_item task
@pytest.mark.asyncio
async def test_embed_item_stores_vector_and_syncs(db, monkeypatch):
    import filearr.tasks.embed as embed_task
    import filearr.tasks.index_sync as index_sync

    s = get_settings()
    monkeypatch.setattr(s, "semantic_enabled", True)
    monkeypatch.setattr(s, "embed_model", "m")
    monkeypatch.setattr(s, "embed_dim", DIM)
    monkeypatch.setattr(embed_task, "SessionLocal", db)
    monkeypatch.setattr(embed_task, "embed_texts", lambda texts, cfg: [list(VEC)])
    synced: list = []

    async def _defer(**kw):
        synced.append(kw["item_ids"])

    monkeypatch.setattr(index_sync.sync_items, "defer_async", _defer)
    monkeypatch.setattr(index_sync, "queue_for_search", _defer)

    lib = await _mk_lib(db)
    iid = await _mk_item(db, lib, "a.pdf")

    assert await embed_task.embed_item(iid) is True
    async with db() as sess:
        it = (await sess.execute(select(Item).where(Item.id == iid))).scalar_one()
        assert it.metadata_ == {}
        got = await vectors.current(sess, [it], s.embedder_config)
        assert got[it.id] == pytest.approx(VEC)
    assert synced == [[iid]]


@pytest.mark.asyncio
async def test_embed_item_noop_when_disabled(db, monkeypatch):
    import filearr.tasks.embed as embed_task

    monkeypatch.setattr(get_settings(), "semantic_enabled", False)
    monkeypatch.setattr(embed_task, "SessionLocal", db)

    def _boom(*a, **k):
        raise AssertionError("embed_texts must not run when disabled")

    monkeypatch.setattr(embed_task, "embed_texts", _boom)

    lib = await _mk_lib(db)
    iid = await _mk_item(db, lib, "a.pdf")
    assert await embed_task.embed_item(iid) is False
    async with db() as sess:
        assert (await sess.scalars(select(ItemEmbedding))).all() == []


# ------------------------------------------------------------ embed_missing
@pytest.mark.asyncio
async def test_embed_missing_caps_and_skips_current(db, monkeypatch):
    import filearr.tasks.embed as embed_task

    s = get_settings()
    monkeypatch.setattr(s, "semantic_enabled", True)
    monkeypatch.setattr(s, "embed_model", "m")
    monkeypatch.setattr(s, "embed_dim", DIM)
    monkeypatch.setattr(s, "embed_backfill_batch", 2)
    monkeypatch.setattr(embed_task, "SessionLocal", db)
    fp = embedder_fingerprint(s.embedder_config)

    recorded: list = []

    class _Deferrer:
        async def batch_defer_async(self, *jobs):
            recorded.extend(j["item_id"] for j in jobs)

    monkeypatch.setattr(embed_task.proc_app, "configure_task", lambda *a, **k: _Deferrer())

    lib = await _mk_lib(db)
    # 3 missing, 1 drifted, 1 current -> 4 eligible, capped at 2
    for i in range(3):
        await _mk_item(db, lib, f"m{i}.pdf")
    await _mk_item(db, lib, "drift.pdf", meta={EMBEDDING_KEY: VEC, FINGERPRINT_KEY: "old"})
    current = await _mk_item(db, lib, "cur.pdf", meta={EMBEDDING_KEY: VEC, FINGERPRINT_KEY: fp})

    n = await embed_task.embed_missing()
    assert n == 2
    assert len(recorded) == 2
    assert current not in recorded  # already-current item never re-embedded


@pytest.mark.asyncio
async def test_embed_missing_finds_every_kind_of_outdated_vector(db, monkeypatch):
    """No fingerprint, an empty one, and another model's on either side of the
    current one in sort order; never the current one or a deleted file."""
    import filearr.tasks.embed as embed_task

    s = get_settings()
    monkeypatch.setattr(s, "semantic_enabled", True)
    monkeypatch.setattr(s, "embed_model", "m")
    monkeypatch.setattr(s, "embed_dim", DIM)
    monkeypatch.setattr(s, "embed_backfill_batch", 50)
    monkeypatch.setattr(embed_task, "SessionLocal", db)
    fp = embedder_fingerprint(s.embedder_config)
    recorded: list = []

    class _Deferrer:
        async def batch_defer_async(self, *jobs):
            recorded.extend(j["item_id"] for j in jobs)

    monkeypatch.setattr(embed_task.proc_app, "configure_task", lambda *a, **k: _Deferrer())
    lib = await _mk_lib(db)
    want = {
        str(await _mk_item(db, lib, "none.pdf")),
        str(await _mk_item(db, lib, "null.pdf", meta={FINGERPRINT_KEY: None})),
        str(await _mk_item(db, lib, "low.pdf", meta={FINGERPRINT_KEY: "!"})),
        str(await _mk_item(db, lib, "high.pdf", meta={FINGERPRINT_KEY: "~~~~"})),
    }
    await _mk_item(db, lib, "cur.pdf", meta={EMBEDDING_KEY: VEC, FINGERPRINT_KEY: fp})
    gone = await _mk_item(db, lib, "gone.pdf")
    async with db() as sess:
        (await sess.get(Item, gone)).status = ItemStatus.missing
        await sess.commit()

    assert await embed_task.embed_missing() == 4
    assert set(recorded) == want


@pytest.mark.asyncio
async def test_embed_item_works_only_when_the_text_changed(db, monkeypatch):
    """The scheduled backfill can re-select an item whose queued embed has not run yet:
    no second inference. A file with new contents gets a new vector."""
    import filearr.tasks.embed as embed_task
    import filearr.tasks.index_sync as index_sync

    s = get_settings()
    monkeypatch.setattr(s, "semantic_enabled", True)
    monkeypatch.setattr(s, "embed_model", "m")
    monkeypatch.setattr(s, "embed_dim", DIM)
    monkeypatch.setattr(embed_task, "SessionLocal", db)
    texts: list = []

    def _embed(batch, cfg):
        texts.extend(batch)
        return [list(VEC)]

    async def _none(**kw):
        return None

    monkeypatch.setattr(embed_task, "embed_texts", _embed)
    monkeypatch.setattr(index_sync, "queue_for_search", _none)
    lib = await _mk_lib(db)
    iid = await _mk_item(db, lib, "cur.pdf", meta={"body_text": "first"})
    assert await embed_task.embed_item(iid) is True
    assert await embed_task.embed_item(iid) is False
    async with db() as sess:
        (await sess.get(Item, uuid.UUID(iid))).metadata_ = {"body_text": "second"}
        await sess.commit()
    assert await embed_task.embed_item(iid) is True
    assert [t.split()[-1] for t in texts] == ["first", "second"]


# ----------------------------------------- vectors of older versions are moved
@pytest.mark.asyncio
async def test_old_vectors_are_moved_out_of_the_metadata(db, monkeypatch):
    import numpy as np

    s = get_settings()
    monkeypatch.setattr(s, "semantic_enabled", True)
    monkeypatch.setattr(s, "embed_model", "m")
    monkeypatch.setattr(s, "embed_dim", 384)
    monkeypatch.setattr(vectors, "MOVE_BATCH", 3)
    cfg = s.embedder_config
    fp = embedder_fingerprint(cfg)
    rng = np.random.default_rng(1)
    # What the model returned and older versions stored: float32 written as JSON.
    real = [[float(x) for x in rng.normal(size=384).astype(np.float32)] for _ in range(8)]
    lib = await _mk_lib(db)
    ids = [
        uuid.UUID(await _mk_item(
            db, lib, f"{n}.pdf", status="missing" if n == 7 else "active",
            meta={"title": f"t{n}", EMBEDDING_KEY: v, FINGERPRINT_KEY: fp},
        ))
        for n, v in enumerate(real)
    ]
    plain = uuid.UUID(await _mk_item(db, lib, "plain.pdf", meta={"a": 1}))
    broken = uuid.UUID(await _mk_item(db, lib, "broken.pdf", meta={FINGERPRINT_KEY: fp}))
    async with db() as sess:
        items = [await sess.get(Item, i) for i in ids]
        before = await vectors.current(sess, items, cfg)  # read from where they are
        assert await vectors.old_ones_left(sess)
        docs = await search_mod.project_items(sess, items, None)
    assert await vectors.move_old(pause_s=0) == 9
    async with db() as sess:
        assert not await vectors.old_ones_left(sess)
        items = [await sess.get(Item, i) for i in ids]
        assert [i.metadata_ for i in items] == [{"title": f"t{n}"} for n in range(8)]
        after = await vectors.current(sess, items, cfg)
        assert after == before == dict(zip(ids, real, strict=True))  # exactly
        # The search documents do not change, so nothing is sent to the search again.
        assert await search_mod.project_items(sess, items, None) == docs
        assert (await sess.get(Item, plain)).metadata_ == {"a": 1}
        assert (await sess.get(Item, broken)).metadata_ == {}
        assert await sess.get(ItemEmbedding, broken) is None
    assert await vectors.move_old(pause_s=0) == 0


@pytest.mark.asyncio
async def test_odd_old_vectors_do_not_stop_the_move(db, monkeypatch):
    lib = await _mk_lib(db)
    odd = [None, {}, "x", [], [None, 0.5], ["a"], [1e300], [[0.1]], {"a": [1]}, 5]
    for n, v in enumerate(odd):
        await _mk_item(db, lib, f"{n}.pdf", meta={"t": n, EMBEDDING_KEY: v, FINGERPRINT_KEY: "f"})
    good = await _mk_item(db, lib, "good.pdf", meta={EMBEDDING_KEY: VEC, FINGERPRINT_KEY: "f"})
    assert await vectors.move_old(pause_s=0) == len(odd) + 1
    async with db() as sess:
        assert [str(i) for i in await sess.scalars(select(ItemEmbedding.item_id))] == [good]
        assert {tuple(m) for m in await sess.scalars(select(Item.metadata_))} == {("t",), ()}


@pytest.mark.asyncio
async def test_a_row_in_use_is_moved_in_the_next_run(db, monkeypatch):
    lib = await _mk_lib(db)
    ids = [
        uuid.UUID(await _mk_item(
            db, lib, f"{n}.pdf", meta={EMBEDDING_KEY: VEC, FINGERPRINT_KEY: "f"}
        ))
        for n in range(3)
    ]
    async with db() as other:
        await other.scalar(select(Item).where(Item.id == ids[1]).with_for_update())
        assert await vectors.move_old(pause_s=0) == 2
        await other.rollback()
    async with db() as sess:
        assert await vectors.old_ones_left(sess)
    assert await vectors.move_old(pause_s=0) == 1


@pytest.mark.asyncio
async def test_nan_is_not_stored(db, monkeypatch):
    lib = await _mk_lib(db)
    iid = uuid.UUID(await _mk_item(db, lib, "a.pdf"))
    async with db() as sess:
        with pytest.raises(ValueError, match="not made of numbers"):
            await vectors.store(sess, iid, [float("nan")], cfg=get_settings().embedder_config,
                                of_text="")


@pytest.mark.asyncio
async def test_a_newer_vector_is_not_overwritten_by_an_old_one(db, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "embed_model", "m")
    monkeypatch.setattr(s, "embed_dim", DIM)
    cfg = s.embedder_config
    lib = await _mk_lib(db)
    iid = uuid.UUID(await _mk_item(
        db, lib, "a.pdf", meta={EMBEDDING_KEY: VEC, FINGERPRINT_KEY: embedder_fingerprint(cfg)}
    ))
    new = [0.5] * len(VEC)
    async with db() as sess:
        await vectors.store(sess, iid, new, cfg=cfg, of_text="x")
        await sess.commit()
    await vectors.move_old(pause_s=0)
    async with db() as sess:
        item = await sess.get(Item, iid)
        assert (await vectors.current(sess, [item], cfg))[iid] == new and item.metadata_ == {}


@pytest.mark.asyncio
async def test_old_vectors_are_moved_even_with_semantic_search_off(db, monkeypatch):
    import filearr.tasks.embed as embed_task

    monkeypatch.setattr(get_settings(), "semantic_enabled", False)
    monkeypatch.setattr(embed_task, "SessionLocal", db)
    lib = await _mk_lib(db)
    await _mk_item(db, lib, "a.pdf", meta={EMBEDDING_KEY: VEC, FINGERPRINT_KEY: "x"})
    assert await embed_task.embed_missing() == 0
    async with db() as sess:
        assert not await vectors.old_ones_left(sess)


@pytest.mark.asyncio
async def test_embed_missing_waits_while_a_full_batch_is_queued(db, monkeypatch):
    """Scheduled every 10 min: a run must not stack a second batch on top of
    one the embed worker has not drained yet."""
    import filearr.tasks.embed as embed_task

    s = get_settings()
    monkeypatch.setattr(s, "semantic_enabled", True)
    monkeypatch.setattr(s, "embed_model", "m")
    monkeypatch.setattr(s, "embed_dim", DIM)
    monkeypatch.setattr(s, "embed_backfill_batch", 2)
    monkeypatch.setattr(embed_task, "SessionLocal", db)
    recorded: list = []

    class _Deferrer:
        async def batch_defer_async(self, *jobs):
            recorded.extend(j["item_id"] for j in jobs)

    monkeypatch.setattr(embed_task.proc_app, "configure_task", lambda *a, **k: _Deferrer())
    lib = await _mk_lib(db)
    for i in range(3):
        await _mk_item(db, lib, f"q{i}.pdf")

    async def _two(_session):
        return 2

    monkeypatch.setattr(embed_task, "_outstanding_embed_jobs", _two)
    assert await embed_task.embed_missing() == 0
    assert recorded == []

    async def _one(_session):
        return 1

    monkeypatch.setattr(embed_task, "_outstanding_embed_jobs", _one)
    assert await embed_task.embed_missing() == 2


def test_embed_backfill_is_scheduled():
    from filearr.maintenance import MAINT_TASKS, TICK_SCHEDULED

    spec = MAINT_TASKS["embed_missing"]
    assert spec.default_cron == "*/10 * * * *"
    assert spec.editable and spec in TICK_SCHEDULED


# ------------------------------------------------------------- semantic stats
@pytest.mark.asyncio
async def test_semantic_snapshot_counts(db, monkeypatch):
    from filearr.embed_stats import semantic_counts as semantic_snapshot

    s = get_settings()
    monkeypatch.setattr(s, "semantic_enabled", True)
    monkeypatch.setattr(s, "embed_model", "m")
    monkeypatch.setattr(s, "embed_dim", DIM)
    fp = embedder_fingerprint(s.embedder_config)

    lib = await _mk_lib(db)
    await _mk_item(db, lib, "e.pdf", meta={EMBEDDING_KEY: VEC, FINGERPRINT_KEY: fp})
    await _mk_item(db, lib, "p.pdf")  # pending
    await _mk_item(db, lib, "d.pdf", meta={EMBEDDING_KEY: VEC, FINGERPRINT_KEY: "old"})

    async with db() as sess:
        snap = await semantic_snapshot(sess)
    assert snap["enabled"] is True
    assert snap["model"] == "m"
    assert snap["embedded_count"] == 1
    assert snap["pending"] == 1
    assert snap["fp_mismatches"] == 1


@pytest.mark.asyncio
async def test_semantic_snapshot_disabled(db, monkeypatch):
    from filearr.embed_stats import semantic_counts as semantic_snapshot

    monkeypatch.setattr(get_settings(), "semantic_enabled", False)
    lib = await _mk_lib(db)
    await _mk_item(db, lib, "x.pdf")
    async with db() as sess:
        snap = await semantic_snapshot(sess)
    assert snap == {
        "enabled": False,
        "model": get_settings().embed_model,
        "embedded_count": 0,
        "pending": 0,
        "fp_mismatches": 0,
    }


# ----------------------------------------------------------------- /similar
@pytest.fixture
async def sim_api(db, monkeypatch):
    from filearr.db import get_session
    from filearr.main import create_app

    get_settings.cache_clear()
    s = get_settings()
    monkeypatch.setattr(s, "auth_enabled", False)

    async def _test_session():
        async with db() as sess:
            yield sess

    app = create_app()
    app.dependency_overrides[get_session] = _test_session
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        yield c, s
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_similar_disabled_409(sim_api, db, monkeypatch):
    client, s = sim_api
    monkeypatch.setattr(s, "semantic_enabled", False)
    lib = await _mk_lib(db)
    iid = await _mk_item(db, lib, "a.pdf")
    r = await client.get(f"/api/v1/items/{iid}/similar")
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_similar_unembedded_409(sim_api, db, monkeypatch):
    client, s = sim_api
    monkeypatch.setattr(s, "semantic_enabled", True)
    monkeypatch.setattr(s, "embed_model", "m")
    monkeypatch.setattr(s, "embed_dim", DIM)
    lib = await _mk_lib(db)
    iid = await _mk_item(db, lib, "a.pdf")  # no embedding
    r = await client.get(f"/api/v1/items/{iid}/similar")
    assert r.status_code == 409


@pytest.mark.asyncio
async def test_similar_returns_hits_excluding_self(sim_api, db, monkeypatch):
    client, s = sim_api
    monkeypatch.setattr(s, "semantic_enabled", True)
    monkeypatch.setattr(s, "embed_model", "m")
    monkeypatch.setattr(s, "embed_dim", DIM)
    fp = embedder_fingerprint(s.embedder_config)
    lib = await _mk_lib(db)
    iid = await _mk_item(db, lib, "a.pdf", meta={EMBEDDING_KEY: VEC, FINGERPRINT_KEY: fp})

    sink: dict = {}
    other = str(uuid.uuid4())
    hits = [
        {"id": iid, "filename": "a.pdf", "body_text": "self", "_vectors": {"default": VEC}},
        {"id": other, "filename": "b.pdf", "title": "B", "path": "/data/l/b.pdf"},
    ]
    fake = _FakeClient(sink, [], hits)
    monkeypatch.setattr("filearr.search.client", lambda: fake)

    r = await client.get(f"/api/v1/items/{iid}/similar?limit=5")
    assert r.status_code == 200, r.text
    body = r.json()
    ids = [h["id"] for h in body["hits"]]
    assert iid not in ids  # self excluded
    assert other in ids
    # index-side machinery stripped from the shaped hit
    assert "body_text" not in body["hits"][0]
    assert "_vectors" not in body["hits"][0]
    # the endpoint asked Meili with the right embedder + sidecar filter
    assert sink["embedder"] == "default"
    assert sink["filter"] == "is_sidecar = false"


# --------------------------------------------------------------------------- #
# huggingface_hub telemetry opt-out (2026-08-10)                               #
# --------------------------------------------------------------------------- #
def test_hf_telemetry_is_disabled_by_importing_embed():
    """``huggingface_hub`` enables telemetry by DEFAULT and reports usage along
    with a download. The one-time model fetch is a disclosed, opt-in network call
    (docs-site/data-collection.md); analytics riding along with it is not.

    Importing :mod:`filearr.embed` must be enough to opt out, because that is the
    only thing guaranteed to have happened before the hub client is constructed —
    relying on compose env alone would leave a bare ``uvicorn`` run, a test, or
    someone's own container silently reporting.
    """
    import os

    import filearr.embed  # noqa: F401  (import is the thing under test)

    assert os.environ["HF_HUB_DISABLE_TELEMETRY"] == "1"
    assert os.environ["DO_NOT_TRACK"] == "1"

    # The library snapshots the env into constants AT IMPORT TIME, so the opt-out
    # is only real if it reaches that snapshot — assert the parsed value, not just
    # the variable we set.
    import huggingface_hub.constants as hf_constants

    assert hf_constants.HF_HUB_DISABLE_TELEMETRY is True


def test_hf_telemetry_optout_respects_an_operator_override(monkeypatch):
    """setdefault, not assignment: an operator who deliberately re-enables
    telemetry keeps that choice rather than having it silently overridden."""
    import importlib
    import os

    monkeypatch.setitem(os.environ, "HF_HUB_DISABLE_TELEMETRY", "0")
    import filearr.embed

    importlib.reload(filearr.embed)
    assert os.environ["HF_HUB_DISABLE_TELEMETRY"] == "0"


# ------------------------------------------------------------- HF_TOKEN
@pytest.mark.parametrize(
    "value",
    ["", "   ", "none", "None", "placeholder", "changeme", "<your token>", "hf_xxx",
     "hf_ ab", "short"],
)
def test_effective_hf_token_treats_placeholders_as_absent(monkeypatch, value):
    from filearr import embed as embed_mod

    monkeypatch.setenv("HF_TOKEN", value)
    assert embed_mod.effective_hf_token() is None
    # removed so huggingface_hub cannot pick the placeholder up implicitly
    assert "HF_TOKEN" not in __import__("os").environ


def test_effective_hf_token_passes_real_token(monkeypatch):
    from filearr import embed as embed_mod

    monkeypatch.setenv("HF_TOKEN", "  hf_abcdefghijklmnop  ")
    assert embed_mod.effective_hf_token() == "hf_abcdefghijklmnop"
    assert __import__("os").environ["HF_TOKEN"] == "hf_abcdefghijklmnop"


def test_effective_hf_token_unset(monkeypatch):
    from filearr import embed as embed_mod

    monkeypatch.delenv("HF_TOKEN", raising=False)
    assert embed_mod.effective_hf_token() is None


def test_build_embedders_quantize_flag():
    """Roadmap §8 (2026-08-20): FILEARR_SEMANTIC_QUANTIZE -> binaryQuantized."""
    from filearr.meili_ops import build_embedders, embedder_matches

    plain = build_embedders(384)
    assert plain.embedders["default"].binary_quantized is None
    q = build_embedders(384, quantize=True)
    assert q.embedders["default"].binary_quantized is True
    # idempotency guard tracks the quantization state too
    assert embedder_matches(plain, 384, quantize=False)
    assert not embedder_matches(plain, 384, quantize=True)
    assert embedder_matches(q, 384, quantize=True)
    assert not embedder_matches(q, 384, quantize=False)

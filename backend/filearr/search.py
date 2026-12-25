"""Meilisearch projection layer.

The index is DERIVED and rebuildable from Postgres at any time — never treat it
as a store of record. Uses meilisearch-python-sdk (async-first)."""

import json
import logging
from datetime import UTC, datetime
from typing import Any

import xxhash
from meilisearch_python_sdk import AsyncClient
from meilisearch_python_sdk.models.settings import (
    Faceting,
    Filter,
    FilterableAttributeFeatures,
    FilterableAttributes,
    Pagination,
    TypoTolerance,
)

from filearr.config import get_settings
from filearr.custom_fields import (
    CustomFieldDef,
    cf_meili_attribute,
    def_from_model,
    project_custom_fields_to_meili,
)
from filearr.exif import strip_gps
from filearr.file_groups import detect_category, detect_group
from filearr.meili_ops import (
    DEFAULT_EMBEDDER_NAME,
    DISABLE_TYPO_ATTRIBUTES,
    FACET_SEARCH_CANDIDATES,
    FACET_SEARCH_DISABLED,
    FILTERABLE_ATTRIBUTES,
    GEO_ATTR,
    RANKING_RULES,
    SEARCHABLE_ATTRIBUTES,
    SORTABLE_ATTRIBUTES,
    STRING_FORM_FILTERABLE,
    build_embedders,
    embedder_matches,
    settings_drift,
)
from filearr.models import Item
from filearr.tenant_tokens import scope_ancestors

logger = logging.getLogger(__name__)

# Meili's own default (100); pinned explicitly so a ``GET /settings`` drift check
# never reports phantom drift on the faceting sub-object just because we omitted it.
MAX_VALUES_PER_FACET = 100


def client() -> AsyncClient:
    s = get_settings()
    return AsyncClient(s.meili_url, s.meili_master_key)


def _facet_value_order() -> dict[str, str]:
    """``sortFacetValuesBy`` map (R2): COUNT-order the genuine facet candidates so
    the most-common value surfaces first (the P3-T12 tag type-ahead consumer),
    ``alpha`` (Meili default) for everything else via the ``*`` wildcard."""
    order: dict[str, str] = {"*": "alpha"}
    order.update({attr: "count" for attr in FACET_SEARCH_CANDIDATES})
    return order


def _filterable_settings(
    cf_filterable: list[str] | None = None,
) -> list[str | FilterableAttributes]:
    """Object-form filterable attributes (P9-T1): disable facet search on the
    high-cardinality numeric fields (``size``/``mtime``/``year``) while leaving
    equality + comparison filtering intact for every attribute. Typed SDK models
    (``FilterableAttributes``/``FilterableAttributeFeatures``/``Filter``), never
    dicts (CLAUDE.md gotcha).

    P4-T6: ``cf_filterable`` (the ``cf_<name>`` attributes of the currently
    ``facetable`` custom fields, computed from the ``custom_fields`` table at
    apply time) is appended STATIC + dynamic. Facet search stays enabled on them
    (they are not in ``FACET_SEARCH_DISABLED``). This settings change only ever
    lands via the rebuild-and-swap path — never an in-place update call.

    R8: attributes in ``meili_ops.STRING_FORM_FILTERABLE`` (today just Meili's
    reserved ``_geo``) go in the SAME payload as PLAIN STRINGS — the documented
    spelling for the geo field, which cannot be rejected on feature-shape grounds
    the way an unverified object-form entry for a reserved field might be. The SDK
    types this parameter ``list[str | FilterableAttributes]`` for exactly that mix."""
    out: list[str | FilterableAttributes] = []
    for attr in [*FILTERABLE_ATTRIBUTES, *(cf_filterable or [])]:
        if attr in STRING_FORM_FILTERABLE:
            out.append(attr)
            continue
        out.append(
            FilterableAttributes(
                attribute_patterns=[attr],
                features=FilterableAttributeFeatures(
                    facet_search=attr not in FACET_SEARCH_DISABLED,
                    filter=Filter(equality=True, comparison=True),
                ),
            )
        )
    return out


def _typo_tolerance() -> TypoTolerance:
    """Typed ``typoTolerance`` (P9-T1): disable fuzzy matching on the structural /
    numeric / hash-shaped fields (``meili_ops.DISABLE_TYPO_ATTRIBUTES`` — derived
    from the ``hashx.HASH_ATTRIBUTES`` single source ∪ ``year``/``size``)."""
    return TypoTolerance(enabled=True, disable_on_attributes=list(DISABLE_TYPO_ATTRIBUTES))


def _faceting() -> Faceting:
    return Faceting(
        max_values_per_facet=MAX_VALUES_PER_FACET,
        sort_facet_values_by=_facet_value_order(),
    )


def _desired_settings(
    cf_filterable: list[str] | None = None,
    cf_sortable: list[str] | None = None,
) -> dict[str, Any]:
    """The managed settings, in the camelCase shape a *projected* ``get_settings()``
    is compared against by ``meili_ops.settings_drift`` (drift-skip idempotency).
    The per-attribute facet-search flag is folded into a hashable ``"attr:bool"``
    token so ``filterableAttributes`` compares set-wise without unhashable dicts.

    P4-T6: the STATIC attribute lists are extended with the dynamic ``cf_<name>``
    filterable/sortable attributes derived from the ``custom_fields`` table so a
    ``facetable``/``sortable`` toggle shows up as genuine settings drift and is
    (re)applied on the next rebuild-and-swap."""
    cf_filterable = cf_filterable or []
    cf_sortable = cf_sortable or []
    return {
        "searchableAttributes": list(SEARCHABLE_ATTRIBUTES),
        # R8: a STRING_FORM_FILTERABLE attribute carries Meili's DEFAULT features,
        # so its drift token is ``:True`` — matching what ``_project_current`` maps
        # a plain-string element (or an echoed default-features object) to.
        "filterableAttributes": [
            f"{attr}:{attr in STRING_FORM_FILTERABLE or attr not in FACET_SEARCH_DISABLED}"
            for attr in [*FILTERABLE_ATTRIBUTES, *cf_filterable]
        ],
        "sortableAttributes": [*SORTABLE_ATTRIBUTES, *cf_sortable],
        "rankingRules": list(RANKING_RULES),
        "typoTolerance": {
            "enabled": True,
            "disableOnAttributes": list(DISABLE_TYPO_ATTRIBUTES),
        },
        "faceting": {
            "maxValuesPerFacet": MAX_VALUES_PER_FACET,
            "sortFacetValuesBy": _facet_value_order(),
        },
        "searchCutoffMs": get_settings().meili_search_cutoff_ms,
        "pagination": {"maxTotalHits": get_settings().meili_max_total_hits},
    }


def _project_current(cur: Any) -> dict[str, Any]:
    """Project a live ``MeilisearchSettings`` down to EXACTLY the managed keys, in
    the same shape as ``_desired_settings`` so ``settings_drift`` compares like for
    like. Meili's default extra typo sub-keys (``disableOnWords`` /
    ``minWordSizeForTypos`` / ``disableOnNumbers``) are intentionally dropped so a
    nested full-dict comparison does not report phantom drift on them.

    NOTE (live-verify, P9 open question): assumes Meili echoes object-form
    filterable attributes and the ``sortFacetValuesBy`` map back on ``GET /settings``
    as set. If a live instance normalises these differently the only cost is an
    (idempotent, harmless) settings re-apply on each boot — never incorrectness."""
    filt: list[str] = []
    for el in cur.filterable_attributes or []:
        if isinstance(el, str):
            filt.append(f"{el}:True")
        else:
            for pat in el.attribute_patterns:
                filt.append(f"{pat}:{el.features.facet_search}")
    tt = cur.typo_tolerance
    fac = cur.faceting
    return {
        "searchableAttributes": list(cur.searchable_attributes or []),
        "filterableAttributes": filt,
        "sortableAttributes": list(cur.sortable_attributes or []),
        "rankingRules": list(cur.ranking_rules or []),
        "typoTolerance": {
            "enabled": tt.enabled if tt else True,
            "disableOnAttributes": list(tt.disable_on_attributes or []) if tt else [],
        },
        "faceting": {
            "maxValuesPerFacet": fac.max_values_per_facet if fac else None,
            "sortFacetValuesBy": dict(fac.sort_facet_values_by or {}) if fac else {},
        },
        "searchCutoffMs": cur.search_cutoff_ms,
        "pagination": {
            "maxTotalHits": cur.pagination.max_total_hits if cur.pagination else None
        },
    }


async def _cf_index_attributes() -> tuple[list[str], list[str]]:
    """Load the dynamic ``cf_<name>`` filterable (facetable) + sortable custom-field
    attributes from the ``custom_fields`` table for the Meili settings (P4-T6).

    Best-effort: any failure (DB unreachable at boot, table absent) degrades to
    the STATIC attribute set — the next rebuild/reconcile repairs it — rather than
    failing ``ensure_index``. Sorted for a deterministic settings-drift compare."""
    try:
        from sqlalchemy import or_, select

        from filearr.db import SessionLocal
        from filearr.models import CustomField

        async with SessionLocal() as session:
            rows = (
                await session.execute(
                    select(
                        CustomField.name, CustomField.facetable, CustomField.sortable
                    ).where(
                        or_(
                            CustomField.facetable.is_(True),
                            CustomField.sortable.is_(True),
                        )
                    )
                )
            ).all()
    except Exception:
        logger.warning(
            "cf index attributes: could not load custom_fields; "
            "falling back to static attribute set",
            exc_info=True,
        )
        return [], []
    filt = sorted(cf_meili_attribute(name) for name, fac, _srt in rows if fac)
    sort = sorted(cf_meili_attribute(name) for name, _fac, srt in rows if srt)
    return filt, sort


async def load_projection_defs() -> list[CustomFieldDef]:
    """Load the ``facetable``/``sortable`` custom-field definitions ``build_doc``
    projects into a search document (P4-T6). Best-effort like
    :func:`_cf_index_attributes`: an unreachable DB yields ``[]`` (the doc simply
    omits ``cf_*`` attributes; the next reconcile/rebuild backfills them)."""
    try:
        from sqlalchemy import or_, select

        from filearr.db import SessionLocal
        from filearr.models import CustomField

        async with SessionLocal() as session:
            rows = (
                (
                    await session.execute(
                        select(CustomField).where(
                            or_(
                                CustomField.facetable.is_(True),
                                CustomField.sortable.is_(True),
                            )
                        )
                    )
                )
                .scalars()
                .all()
            )
        return [def_from_model(r) for r in rows]
    except Exception:
        logger.warning(
            "projection defs: could not load custom_fields; "
            "documents will omit cf_* attributes",
            exc_info=True,
        )
        return []


async def _apply_embedder_settings(
    index: Any, *, task_sink: list[Any] | None = None
) -> None:
    """P3-T8: ensure the ``userProvided`` ``default`` embedder exists on ``index``
    when semantic search is enabled — idempotently and INDEPENDENTLY of the
    settings-drift gate (so a freshly-enabled install applies it even when the
    keyword settings already match). No-op when semantic search is disabled, so a
    default install never carries an embedder in its Meili settings (drift-safe).

    Vectors ride each document's ``_vectors`` block (userProvided source); this
    only registers the embedder's identity + dimensions so Meili stores and ANN-
    indexes them. ``task_sink`` (shadow-rebuild path) collects the settings task so
    the caller can wait for it before swapping."""
    s = get_settings()
    if not s.semantic_enabled:
        return
    current = await index.get_embedders()
    quantize = bool(s.semantic_quantize)
    if embedder_matches(current, s.embed_dim, quantize=quantize):
        return
    # Un-quantizing a live index is impossible in Meili (binaryQuantized is
    # one-way); when the live embedder is quantized and the setting turned off,
    # the boot path logs and leaves it — rebuild-index is the un-quantize path.
    live = (getattr(current, "embedders", None) or {}).get(DEFAULT_EMBEDDER_NAME)
    if live is not None and bool(getattr(live, "binary_quantized", None)) and not quantize:
        logger.warning(
            "semantic embedder is binary-quantized but FILEARR_SEMANTIC_QUANTIZE "
            "is off; Meili cannot un-quantize in place — run rebuild-index to "
            "rebuild unquantized"
        )
        return
    info = await index.update_embedders(build_embedders(s.embed_dim, quantize=quantize))
    if task_sink is not None:
        task_sink.append(info)


async def _apply_settings(
    index: Any,
    *,
    task_sink: list[Any] | None = None,
    cf_filterable: list[str] | None = None,
    cf_sortable: list[str] | None = None,
) -> list[str]:
    """Apply the phase-9 target settings to ``index`` idempotently.

    THE single spec-driven settings helper (P9-T1/T2). ``ensure_index()`` calls it
    for the live index; P9-T5's shadow-index rebuild calls it for the shadow so
    both carry provably identical settings (verified by ``settings_drift``). Returns
    the drifted setting keys that were (re)applied — empty when the index already
    matches, so a second boot performs no settings work (idempotent).

    ``task_sink`` (P9-T5): when provided, the ``TaskInfo`` objects returned by each
    Meili settings-update call are appended to it, so the shadow-rebuild path can
    wait for those async settings tasks to finish before swapping the shadow into
    place. ``ensure_index()`` omits it (fire-and-forget at boot is fine).

    P4-T6: ``cf_filterable``/``cf_sortable`` are the dynamic ``cf_<name>``
    attributes from the ``custom_fields`` table. When BOTH are omitted they are
    loaded here via :func:`_cf_index_attributes` (so ``ensure_index`` and the
    shadow rebuild both pick up the current custom-field facet/sort config); pass
    explicit lists to bypass the load (tests / callers that already have them)."""
    if cf_filterable is None and cf_sortable is None:
        cf_filterable, cf_sortable = await _cf_index_attributes()
    cf_filterable = cf_filterable or []
    cf_sortable = cf_sortable or []
    # P3-T8: embedder settings are applied independently of the keyword-settings
    # drift gate below (a freshly-enabled semantic install must register the
    # embedder even when every other setting already matches).
    await _apply_embedder_settings(index, task_sink=task_sink)
    current = _project_current(await index.get_settings())
    drift = settings_drift(current, _desired_settings(cf_filterable, cf_sortable))
    if not drift:
        return []
    # Only the drifted keys are re-sent (review-3 A10): re-sending an unchanged
    # filterable/searchable list on a live 1.7M-doc index is an in-place
    # reindex while serving, so a pagination-only drift must not trigger one.
    appliers = {
        "searchableAttributes": lambda: index.update_searchable_attributes(
            list(SEARCHABLE_ATTRIBUTES)
        ),
        "filterableAttributes": lambda: index.update_filterable_attributes(
            _filterable_settings(cf_filterable)
        ),
        "sortableAttributes": lambda: index.update_sortable_attributes(
            [*SORTABLE_ATTRIBUTES, *cf_sortable]
        ),
        # P3-T2 recency: custom ranking rule (recency_bucket:asc) after exactness
        "rankingRules": lambda: index.update_ranking_rules(list(RANKING_RULES)),
        # numeric/hash/structural fields must not fuzzy-match (SDK typed model)
        "typoTolerance": lambda: index.update_typo_tolerance(_typo_tolerance()),
        # facet-value ordering: count for the type-ahead candidates (R2)
        "faceting": lambda: index.update_faceting(_faceting()),
        # crafted-query DoS circuit-breaker (P9-T2): bound worst-case search time
        "searchCutoffMs": lambda: index.update_search_cutoff_ms(
            get_settings().meili_search_cutoff_ms
        ),
        # how deep results can be paged (review-3 A7)
        "pagination": lambda: index.update_pagination(
            Pagination(max_total_hits=get_settings().meili_max_total_hits)
        ),
    }
    infos = [await appliers[key]() for key in appliers if key in drift]
    if task_sink is not None:
        task_sink.extend(infos)
    return drift


async def ensure_index() -> None:
    s = get_settings()
    async with client() as c:
        index = await c.get_or_create_index(s.meili_index, primary_key="id")
        # FIX-2: get_or_create_index only sets primary_key when it CREATES the
        # index. If the index already existed (e.g. an implicit index created by
        # some earlier document push, as happened after the 1.49 volume wipe) its
        # primaryKey may be null or, worse, wrong. Enforce it here so every
        # projection has a stable "id" primary key.
        #   * None  -> set it now (Meili allows this while the index is empty;
        #              ensure_index runs at boot before any sync task fires).
        #   * "id"  -> already correct, nothing to do.
        #   * other -> refuse loudly rather than silently mis-projecting onto an
        #              index keyed on the wrong field.
        if index.primary_key is None:
            await index.update(primary_key="id")
        elif index.primary_key != "id":
            raise RuntimeError(
                f"Meili index {s.meili_index!r} has primary_key "
                f"{index.primary_key!r}, expected 'id'. Refusing to project onto a "
                "mismatched index -- drop and rebuild it (rebuild_index) first."
            )
        await _apply_settings(index)


# P3-T2 recency buckets. Coarse, monotonic-with-age integer buckets over the
# days-since-mtime axis. Deliberately COARSE (five buckets, not raw days/epoch) so
# the ``recency_bucket:asc`` custom ranking rule only breaks ties among otherwise
# equally-relevant hits instead of dominating relevance. Bucket boundaries (upper-
# exclusive, in days): 0 = [0, 7), 1 = [7, 30), 2 = [30, 180), 3 = [180, 365),
# 4 = [365, inf) AND unknown/missing mtime. A future-dated mtime (negative age)
# lands in bucket 0 (treated as "just touched"). Meili-only + disposable: derived
# in the projection, never persisted to Postgres (invariant 1).
_RECENCY_BUCKET_DAYS: tuple[int, ...] = (7, 30, 180, 365)
RECENCY_OLDEST_BUCKET: int = len(_RECENCY_BUCKET_DAYS)  # == 4

# FIX-3: how far into the future an mtime may sit before it is treated as SUSPECT
# (a bogus timestamp from a bad copy tool / mis-set camera clock) rather than as
# "just touched". A small window absorbs genuine clock skew between the scanner
# host and the file's source filesystem; anything past it buckets OLDEST so it
# can never dominate a recency tie-break or a "newest" sort.
_FUTURE_SKEW_SECONDS: int = 48 * 3600


def recency_bucket(mtime: datetime | None, now: datetime | None = None) -> int:
    """Bucket ``mtime`` into a coarse recency band (0 = newest ... 4 = oldest).

    ``None`` mtime (or one with no usable timestamp) falls in the oldest bucket so
    an undated item never spuriously wins a recency tie-break. Pure and
    now-injectable so boundary cases are deterministically testable.

    FIX-3 (future-mtime bug): a timestamp more than ``_FUTURE_SKEW_SECONDS`` (48h)
    in the future is SUSPECT — it lands in the OLDEST bucket (4), NOT bucket 0.
    Previously any future date bucketed 0 ("just touched"), so files with bogus
    future mtimes floated to the top of recency-ranked results. A future date
    WITHIN the 48h skew window still counts as freshly-touched (bucket 0)."""
    if mtime is None:
        return RECENCY_OLDEST_BUCKET
    now = now or datetime.now(UTC)
    if (mtime - now).total_seconds() > _FUTURE_SKEW_SECONDS:
        # Bogus future timestamp — treat as suspect, never as "newest".
        return RECENCY_OLDEST_BUCKET
    days = (now - mtime).days
    for bucket, upper in enumerate(_RECENCY_BUCKET_DAYS):
        if days < upper:
            return bucket
    return RECENCY_OLDEST_BUCKET


def _index_body_text(value: Any) -> str | None:
    """Cap the stored ``body_text`` down to the Meili INDEX ceiling (P3-T5).

    ``metadata_.body_text`` is stored up to ``body_text_max_chars`` (100k) in
    Postgres; only the first ``body_text_index_chars`` (20k) are projected into
    the searchable Meili attribute — index-bloat control (the prefix carries the
    overwhelming majority of useful matches). Non-string / empty → omit."""
    if not isinstance(value, str) or not value:
        return None
    cap = get_settings().body_text_index_chars
    return value[:cap] if len(value) > cap else value


def _combined_body(meta: dict[str, Any]) -> str | None:
    """Join native ``body_text`` (P3-T5) and OCR ``ocr_text`` (P3-T6) into the one
    searchable body field. OCR text is searchable via the SAME attribute and the
    SAME index cap as native document text — a scanned PDF/image and a text PDF hit
    the same snippet/highlight path. Either source may be absent."""
    parts = [
        v for v in (meta.get("body_text"), meta.get("ocr_text"))
        if isinstance(v, str) and v
    ]
    if not parts:
        return None
    return "\n".join(parts)


def _project_exif(meta: dict[str, Any], expose_gps: bool) -> dict[str, Any]:
    """Project the ``exif.*`` namespaced facts (P3-T11) into the search document,
    GATING GPS behind the per-library ``expose_gps`` flag.

    GPS keys live RAW in ``metadata_`` (extracted truth) but are stripped from the
    projection unless the library opted in — the CWE-1230 default-hidden gate (R5).
    ``strip_gps`` also matches the ``exif.gps_*`` namespaced keys (its last-segment
    rule), so an unexposed library never ships a GPS coordinate into Meili (or,
    therefore, into a ``/search`` hit or a facet)."""
    exif = {k: v for k, v in meta.items() if k.startswith("exif.")}
    if not exif:
        return {}
    if not expose_gps:
        exif = strip_gps(exif)
    return exif


# --------------------------------------------------------------------------- #
# R8 (roadmap §8) — the Meilisearch ``_geo`` projection.                        #
#                                                                               #
# THE GPS EXPOSURE GATE IS NOT HERE. It lives in exactly two places and must    #
# stay there: (1) ``filearr.exif.strip_gps`` (the pure key filter) and (2) the  #
# per-library ``Library.expose_gps`` column that callers resolve and pass in as #
# ``build_doc(..., expose_gps=...)``. This function is only the SHAPE           #
# conversion; it refuses to emit anything when the caller says the library has  #
# not opted in. Do NOT "helpfully" move the decision into an extractor: the     #
# extractors deliberately store GPS RAW in ``metadata_`` (invariant 2 —         #
# extracted truth is never edited), and a gate placed there would both lose     #
# that truth and silently stop applying the moment a new extractor appears.     #
# CWE-1230; see ``filearr/exif.py`` for the full rationale.                     #
# --------------------------------------------------------------------------- #
_GEO_LAT_KEY = "exif.gps_latitude"
_GEO_LNG_KEY = "exif.gps_longitude"


def _coord(value: Any, limit: float) -> float | None:
    """Coerce one coordinate to a finite float inside ``[-limit, limit]``.

    Returns ``None`` — meaning "drop the whole point" — for anything else. A
    malformed pair is DROPPED, never clamped: clamping a garbage coordinate would
    invent a location the camera never recorded and place the file somewhere real
    on a map, which is worse than having no pin at all. ``bool`` is rejected
    explicitly (it is an ``int`` subclass, and ``True`` is not a latitude), and
    strings are accepted because exiftool output is untrusted parser output that
    has historically arrived as either numbers or numeric strings."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    # NaN/±inf: ``out != out`` catches NaN, the range test catches the infinities.
    if out != out or not (-limit <= out <= limit):
        return None
    return out


def geo_point(meta: dict[str, Any], expose_gps: bool) -> dict[str, float] | None:
    """The ``{"lat": ..., "lng": ...}`` object Meilisearch requires under ``_geo``,
    or ``None`` when this document must not carry one.

    ``None`` (i.e. the document is emitted with NO ``_geo`` key at all) whenever:

    * the owning library has not opted in (``expose_gps`` false) — the CWE-1230
      gate. Emitting an empty/placeholder geo object would still let a geo query
      confirm "this deployment holds a photo, just not near you"; ABSENCE is what
      makes the gate honest, so a geo filter cannot even indirectly leak that a
      located photo exists;
    * either coordinate is missing (a partial pair is not a location); or
    * either coordinate is non-finite or out of range (see :func:`_coord`).

    Latitude ∈ [-90, 90], longitude ∈ [-180, 180] — Meilisearch rejects a document
    outside those bounds with ``invalid_document_geo_field``, which would fail the
    WHOLE indexing batch, so validating here also protects unrelated documents from
    one bad EXIF record."""
    if not expose_gps:
        return None
    lat = _coord(meta.get(_GEO_LAT_KEY), 90.0)
    lng = _coord(meta.get(_GEO_LNG_KEY), 180.0)
    if lat is None or lng is None:
        return None
    return {"lat": lat, "lng": lng}


def _index_archive_members(value: Any) -> str | None:
    """Cap the stored ``archive_members`` string down to the Meili INDEX ceiling
    (P3-T13). ``metadata_.archive_members`` is already stored capped, but the
    projection re-applies ``archive_members_index_chars`` defensively so a rebuild
    from an older, larger stored value still respects the index-bloat bound.
    Non-string / empty -> omit."""
    if not isinstance(value, str) or not value:
        return None
    cap = get_settings().archive_members_index_chars
    return value[:cap] if len(value) > cap else value


#: A caller that does not know about vectors would write a document without one, and
#: nobody would notice until the semantic search finds less and less.
_NOT_SAID: Any = object()


def build_doc(
    item: Item,
    custom_defs: list[CustomFieldDef] | None = None,
    *,
    expose_gps: bool = False,
    parent_path_scope: str | None = None,
    perm: dict[str, Any] | None = None,
    vector: Any = _NOT_SAID,
) -> dict[str, Any]:
    """Flatten an Item (with user_metadata overlaid) into a search document.

    ``custom_defs`` (P4-T6): the ``facetable``/``sortable`` custom-field
    definitions to project. Each such field's effective value is emitted under
    ``cf_<name>`` (``date`` -> epoch int for stable facet typing); non-facetable /
    non-sortable fields are NOT projected (still visible via the Raw tab / PATCH
    response). Callers load the defs ONCE per batch (``load_projection_defs``) and
    pass them in — build_doc never touches the DB. The hardcoded top-level fields
    below (``artist``/``album``/``author``/``codec``/``resolution``/``genre``) are
    the profiles' ``facetable``/``sortable`` flags made concrete: those flags in
    ``filearr.profiles.METADATA_PROFILES`` are the source of truth for which lines
    exist here.

    **P10-T11/T12 note:** the item's network-open location (``share_url`` /
    ``share_source``) is deliberately NOT projected here. Share hints and central
    ``agent_share_maps`` mappings change without any item mutation, so baking a
    resolved URL into this disposable doc would go stale and force a reindex on
    every share-map edit; it is resolved at display time in
    ``api.items.get_item`` (``filearr.share_resolution``) instead."""
    meta = {**item.metadata_, **item.user_metadata}
    mtime_epoch = int(item.mtime.timestamp()) if item.mtime else None
    # FIX-3: clamp the SORT key to "now" so a bogus FUTURE mtime cannot float to
    # the top of a sort=newest (which uses mtime_sort:desc). The RAW ``mtime`` is
    # left untouched for display and range filters; only the derived sort key is
    # clamped. Computed at indexing time (now), so re-projecting an old doc via
    # rebuild-index re-clamps against the then-current clock.
    now_epoch = int(datetime.now(UTC).timestamp())
    doc = {
        "id": str(item.id),
        "library_id": str(item.library_id),
        # W8 File Extension Similarity Taxonomy (the authoritative successor to the
        # removed media_type): the coarse ``file_category`` parent + the finer
        # ``file_group`` child. PREFER the STORED item columns (set at scan/replication time by the
        # DB-backed ``filearr.taxonomy`` service, so a runtime taxonomy EDIT is
        # reflected after a rescan); fall back to the pure SEED classifier when a row
        # predates W8-A / was never re-scanned (build_doc has no DB session, so it
        # cannot read the live taxonomy itself — that seed-vs-runtime split is
        # documented in ``filearr.file_groups`` / ``filearr.taxonomy``). Keyed on
        # ``rel_path`` (identity, invariant 3), falling back to the absolute
        # ``path``. A SIDECAR gets its OWN extension's group (e.g. a poster.jpg
        # sidecar -> raster-photo), NOT the parent's. Both are filterable Meili
        # facets — adding them is genuine settings drift → a rebuild-index re-projects
        # existing docs (ops runbook).
        "file_category": item.file_category or detect_category(item.rel_path or item.path or ""),
        "file_group": item.file_group or detect_group(item.rel_path or item.path or ""),
        "status": item.status.value,
        "path": item.path,
        "rel_path": item.rel_path,
        "filename": item.filename,
        "extension": item.extension,
        "size": item.size,
        "mtime": mtime_epoch,
        # FIX-3 clamped sort key: min(mtime, index-time-now); None-safe.
        "mtime_sort": min(mtime_epoch, now_epoch) if mtime_epoch is not None else None,
        # P3-T2 recency tie-breaker bucket (Meili-only, disposable).
        "recency_bucket": recency_bucket(item.mtime),
        # P3-T1 exact-hash search targets (scan-time xxh3 digests).
        "quick_hash": item.quick_hash,
        "content_hash": item.content_hash,
        "title": item.title or meta.get("title") or item.filename,
        "year": item.year or meta.get("year"),
        "tags": item.tags,
        "artist": meta.get("artist"),
        "album": meta.get("album"),
        "author": meta.get("author"),
        "codec": meta.get("video_codec") or meta.get("audio_codec"),
        "resolution": meta.get("resolution"),
        "genre": meta.get("genre"),
        # P3-T5 searchable document body text (index-capped; snippets/highlighting).
        # P3-T5 native body text + P3-T6 OCR text (same searchable field/caps).
        "body_text": _index_body_text(_combined_body(meta)),
        # P3-T13 searchable archive member names (index-capped; "which archive
        # CONTAINS a file named X"). Meili-searchable only (LAST attribute).
        "archive_members": _index_archive_members(meta.get("archive_members")),
        # Roadmap §5 P3 provenance: the download-source URL (xattr / Zone.Identifier),
        # searchable last so a name/body hit outranks a "came from that site" hit.
        "origin_url": meta.get("origin_url"),
        "is_sidecar": item.sidecar_of is not None,
        "sidecar_of": str(item.sidecar_of) if item.sidecar_of else None,
        # P6-T3 RBAC scope key: the ARRAY of every ltree ancestor covering this
        # item, so a grant-scope equality test on the array matches by prefix. A
        # sidecar inherits its PARENT's scope when the caller supplies it
        # (``parent_path_scope`` — sidecars carry the parent's visibility, T3
        # ``sidecar_of``); otherwise it falls back to its own scan-time scope,
        # which for a real filesystem sidecar shares the parent's directory
        # ancestors anyway (directory-prefix grants inherit either way). An item
        # with no ``path_scope`` yet (pre-P6 rows, not re-scanned) projects ``[]``
        # → invisible to scope-filtered principals (fail-closed) but unaffected
        # for admin / auth-off (which inject no filter).
        "path_scope": list(
            scope_ancestors(
                (parent_path_scope if item.sidecar_of and parent_path_scope else item.path_scope)
                or ""
            )
        ),
    }
    # 2026-08-23 permission projection (filearr.permission_projection): the
    # newest W7 snapshot reduced to who-can-read / world-readable / owner. Items
    # without a snapshot project the empty shape so the filters stay total.
    from filearr.permission_projection import EMPTY_SUMMARY

    summary = perm if perm is not None else EMPTY_SUMMARY
    doc["perm_principals"] = list(summary.get("perm_principals") or [])
    doc["perm_world"] = bool(summary.get("perm_world"))
    doc["perm_owner"] = summary.get("perm_owner")
    # 2026-08-26: effective read tier (anonymous / authenticated / restricted;
    # null = no ACL collected) and whether the SMB share layer disagrees with
    # the object's own ACL.
    doc["perm_exposure"] = summary.get("perm_exposure")
    doc["perm_share_mismatch"] = bool(summary.get("perm_share_mismatch"))
    if custom_defs:
        # P4-T6: project facetable/sortable custom fields under cf_<name>. Only
        # emitted when a value exists; the FILTERABLE/SORTABLE settings side is
        # handled at ensure_index/rebuild time and only via rebuild-and-swap.
        doc.update(project_custom_fields_to_meili(item.effective_metadata, custom_defs))
    # P3-T11: exif.* facts, GPS gated by the library's expose_gps flag (default
    # false => GPS absent from the projection, facets, and /search hits).
    doc.update(_project_exif(meta, expose_gps))
    # R8: the Meili ``_geo`` point for geo filters/sorting, behind the SAME gate.
    # Emitted ONLY when the library opted in AND the stored coordinates are a valid
    # finite pair; otherwise the key is absent entirely (never null, never a
    # placeholder), so a ``_geoRadius``/``_geoBoundingBox`` query cannot confirm the
    # existence of a located file in an un-exposed library. NOTE for the next
    # reader: documents are always written whole (``replace_docs``), which is
    # what removes a ``_geo`` a previous exposure wrote.
    geo = geo_point(meta, expose_gps)
    if geo is not None:
        doc[GEO_ATTR] = geo
    # P3-T8: attach the semantic vector under _vectors ONLY when semantic search is
    # enabled AND the item carries a fingerprint-matching embedding. A drifted
    # (old-model) or missing vector is silently omitted — never mixed with current
    # ones (the /stats semantic section counts the mismatches for observability).
    if get_settings().semantic_enabled:
        if vector is _NOT_SAID:
            raise TypeError("build_doc needs the item's vector, or None: see filearr.vectors")
        if vector:
            doc["_vectors"] = {DEFAULT_EMBEDDER_NAME: vector}
        else:
            # An EXPLICIT null, never an absent key. With a ``userProvided``
            # embedder registered, Meilisearch (>= the 1.12 indexer; verified on
            # 1.53) FAILS the whole document task for any NEW document that has
            # no ``_vectors.<embedder>`` ("no vectors provided for document
            # ..."), and ``upsert_docs`` is fire-and-forget -- so every scan
            # batch was silently rejected and the index held only the items
            # that had already been embedded (live 2026-08-17: 14,994 docs vs
            # 1,373,576 active items). ``null`` = "this embedder has no vector
            # for this doc, do not generate one" and is accepted on insert; on
            # an UPDATE it also drops a stale (drifted-model) vector, which is
            # exactly the never-mix rule above.
            doc["_vectors"] = {DEFAULT_EMBEDDER_NAME: None}
    doc[SIGNATURE_ATTR] = doc_signature(doc)
    return doc


#: A fingerprint of everything else in the document. Displayed only (not searchable,
#: filterable or returned by the API): the nightly check compares it with what
#: Postgres would produce now, instead of rewriting every document to be sure.
SIGNATURE_ATTR = "proj_sig"
#: Depends on the clock, not on the item: would never settle for a future mtime.
_UNSIGNED = frozenset({SIGNATURE_ATTR, "mtime_sort"})


def doc_signature(doc: dict[str, Any]) -> str:
    """Equal signatures mean equal documents, whatever changed in between: the row,
    a parent's scope, a permission snapshot, a setting or ``build_doc`` itself."""
    payload = json.dumps(
        {k: v for k, v in doc.items() if k not in _UNSIGNED},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return xxhash.xxh3_64_hexdigest(payload.encode("utf-8", "surrogatepass"))


async def project_items(session: Any, items: list[Item], custom_defs: list | None) -> list[dict]:
    """Current documents for ``items``, with everything that lives outside the row:
    the library's GPS opt-in, the parent's scope and the newest permissions."""
    from sqlalchemy import select

    from filearr import vectors
    from filearr.models import Library
    from filearr.permission_projection import permission_summary_map

    if not items:
        return []
    lib_ids = {i.library_id for i in items}
    expose = dict(
        (
            await session.execute(
                select(Library.id, Library.expose_gps).where(Library.id.in_(lib_ids))
            )
        ).all()
    )
    pscope = await parent_scope_map(session, items)
    perms = await permission_summary_map(session, items)
    vecs = await vectors.for_projection(session, items)
    return [
        build_doc(
            i,
            custom_defs,
            expose_gps=bool(expose.get(i.library_id, False)),
            parent_path_scope=pscope.get(i.sidecar_of),
            perm=perms.get(i.id),
            vector=vecs.get(i.id),
        )
        for i in items
    ]


async def parent_scope_map(session: Any, items: list[Item]) -> dict[Any, str | None]:
    """``{parent_item_id: path_scope}`` for the sidecars in ``items`` (P6-T3).

    Sidecars inherit their PARENT's RBAC scope (T3 ``sidecar_of``); this
    batch-loads the parents' ``path_scope`` so ``build_doc`` can project it. A
    parent already present in ``items`` is reused; the rest are fetched in one
    query. A missing / NULL parent scope simply falls back to the sidecar's own
    scope inside ``build_doc``. Returns ``{}`` when the batch has no sidecars."""
    from sqlalchemy import select

    have: dict[Any, str | None] = {i.id: i.path_scope for i in items}
    need = {i.sidecar_of for i in items if i.sidecar_of and i.sidecar_of not in have}
    if need:
        rows = (
            await session.execute(select(Item.id, Item.path_scope).where(Item.id.in_(need)))
        ).all()
        for pid, ps in rows:
            have[pid] = ps
    return have


class MeiliWriteFailed(RuntimeError):
    """A document write task finished ``failed`` inside Meilisearch. Carries
    Meili's own error code + message so the failed job says WHY."""

    def __init__(self, task_uid: int | None, code: str | None, message: str) -> None:
        self.task_uid = task_uid
        self.code = code
        super().__init__(f"meilisearch task {task_uid} failed [{code or '?'}]: {message}")


async def _ack_write(c: Any, info: Any, what: str) -> None:
    """Wait (bounded by ``meili_write_ack_seconds``) for a document-write task
    and raise :class:`MeiliWriteFailed` on a definitive failure. A task still
    queued/processing at the deadline is trusted (busy queue != failure).
    Tolerates fake clients without ``wait_for_task`` (tests) and any transport
    error while waiting (the write itself already succeeded)."""
    budget = float(get_settings().meili_write_ack_seconds or 0)
    if budget <= 0:
        return
    wait = getattr(c, "wait_for_task", None)
    uid = getattr(info, "task_uid", None)
    if wait is None or uid is None:
        return
    try:
        res = await wait(uid, timeout_in_ms=int(budget * 1000))
    except Exception as exc:  # noqa: BLE001 - timeout / transport: not a failure
        logger.debug("meili %s task %s not settled within %.0fs (%s)", what, uid, budget, exc)
        return
    status = getattr(res, "status", None)
    if status == "failed":
        err = getattr(res, "error", None) or {}
        raise MeiliWriteFailed(
            uid,
            err.get("code") if isinstance(err, dict) else None,
            (err.get("message") if isinstance(err, dict) else str(err)) or "unknown error",
        )


async def replace_docs(docs: list[dict[str, Any]]) -> None:
    """Write complete documents (Meili ``POST /documents``, add-or-REPLACE).

    Never the merging ``PUT``: it keeps every field the new document leaves out, so a
    cleared custom field, a dropped EXIF key or the location of a library that no
    longer exposes it stayed searchable. ``primary_key`` is passed so that an index
    without one gets "id" instead of Meili's guess."""
    if not docs:
        return
    s = get_settings()
    async with client() as c:
        info = await c.index(s.meili_index).add_documents(docs, primary_key="id")
        await _ack_write(c, info, "replace")


async def delete_docs(ids: list[str]) -> None:
    s = get_settings()
    async with client() as c:
        info = await c.index(s.meili_index).delete_documents(ids)
        await _ack_write(c, info, "delete")

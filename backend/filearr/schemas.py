"""Pydantic API schemas."""

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)

from filearr.models import HashPolicy


def _validate_extract_overrides(v: dict | None) -> dict | None:
    """Shared LibraryIn/LibraryUpdate check for ``extract_overrides``: keys
    must be allow-listed (config.EXTRACT_OVERRIDE_KEYS), values positive
    numbers. ``{}`` normalises to None (= no overrides)."""
    if v is None:
        return None
    from filearr.config import EXTRACT_OVERRIDE_KEYS

    unknown = sorted(set(v) - EXTRACT_OVERRIDE_KEYS)
    if unknown:
        raise ValueError(
            f"unknown extract_overrides key(s) {unknown}; "
            f"allowed: {sorted(EXTRACT_OVERRIDE_KEYS)}"
        )
    for key, value in v.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ValueError(f"extract_overrides[{key!r}] must be a positive number")
    return v or None


# Library name / root_path on WRITE: surrounding whitespace stripped, then
# non-empty. A trailing-space name makes the typed-name delete confirmation
# unguessable (whitespace is invisible), and a blank root walks nothing.
NonBlankStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def _validate_globs(v: list[str] | None, include: bool) -> list[str] | None:
    """Shared LibraryIn/LibraryUpdate glob check: every line must compile under
    the same ``GitIgnoreSpec`` construction the scan walk uses
    (``presets.build_exclusion_spec``), else 422 naming the bad line(s)."""
    if v is None:
        return None
    from filearr.presets import glob_errors

    errors = glob_errors(v, include=include)
    if errors:
        raise ValueError("; ".join(errors))
    return v


#: Library description cap (characters, after stripping). A note, not a document.
LIBRARY_DESCRIPTION_MAX = 2000


def _clean_description(v: str | None) -> str | None:
    """Strip; blank -> None (nothing to show); over the cap -> 422."""
    if v is None:
        return None
    v = v.strip()
    if not v:
        return None
    if len(v) > LIBRARY_DESCRIPTION_MAX:
        raise ValueError(
            f"description must be at most {LIBRARY_DESCRIPTION_MAX} characters (got {len(v)})"
        )
    return v


class _LibraryFields(BaseModel):
    """Every client-settable library field, shared by the write model
    (:class:`LibraryIn`, which adds write-time validation) and the read model
    (:class:`LibraryOut`, which must serialise ANY stored row — a validator here
    would 500 the listing on a legacy value)."""

    name: str
    # Optional operator note shown under the name in the console (not indexed).
    description: str | None = None
    root_path: str
    # W8-B taxonomy gating (replaced the MediaType-keyed ``enabled_types``). A file
    # is included iff its file_group is in ``enabled_groups`` OR its file_category is
    # in ``enabled_categories`` (a category admits all its groups). BOTH empty = all.
    enabled_categories: list[str] = Field(default_factory=list)
    enabled_groups: list[str] = Field(default_factory=list)
    include_globs: list[str] = Field(default_factory=list)
    exclude_globs: list[str] = Field(default_factory=list)
    # P2-T3/T5 indexing controls. ``enabled_presets`` holds preset-bundle
    # names plus ``-name`` opt-out sentinels for default-on bundles; empty =
    # "no explicit config" (default-on bundles like hidden_dotfiles still apply,
    # resolved at scan time).
    enabled_presets: list[str] = Field(default_factory=list)
    scan_cron: str | None = None
    watch_mode: bool = False
    # T7 hash policy. 'auto' (default): network root -> quick_only, local -> full.
    # 'full': always full-hash (up to ceiling). 'quick_only': never full-hash.
    hash_policy: HashPolicy = HashPolicy.auto
    # Per-library override of the global full-hash size ceiling (bytes). Must be a
    # positive integer when set; null falls back to FILEARR_SCAN_HASH_FULL_MAX_BYTES.
    hash_full_max_bytes: int | None = Field(default=None, gt=0)
    # Source-system path prefix for translating container paths back to native
    # paths (e.g. '/mnt/user/media' or a UNC prefix). Optional.
    native_prefix: str | None = None
    # USER-facing network location of the library root (UI-T12): a UNC path
    # (\\tower\media), an smb:// URL, or a local mount (/Volumes/media). Drives
    # the UI open-location links + copy-path display. DISTINCT from native_prefix.
    share_prefix: str | None = None
    # P3-T6 (R4): opt this library into the CPU-costly Tesseract OCR pass.
    # Global default OFF; per-library toggle, default false.
    ocr_enabled: bool = False
    # LLM/RAG M2: opt this library into passage chunking (doc_chunks store +
    # retrieve_passages RAG). Default false — the chunk+embed pass is real cost.
    chunking_enabled: bool = False
    # P3-T11 (R5, CWE-1230): expose extracted GPS/location metadata for this
    # library. Default false = GPS stripped from projection + API (privacy-safe).
    expose_gps: bool = False
    # Scan-accounting opt-in: also enumerate PRUNED subtrees (cheap scandir count,
    # no stat/ingest) so `seen + excluded + pruned_files` reconciles exactly with
    # the on-disk file count. Default false — that pass fully lists trees we
    # deliberately skip, which is slow on rclone/SMB where big pruned trees
    # (.git/.venv) live. Enable when an item count disagrees with the OS.
    count_pruned_files: bool = False
    # Percent of the library that may change or vanish in one scan before a warning;
    # 0 = never warn, null = the default (20).
    change_limit_pct: int | None = None
    # Re-read files now and then and compare them with their checksum (not for agents).
    verify_files: bool = False
    # Per-library extraction-limit overrides: allow-listed Settings keys
    # (timeouts + size/decompression ceilings) overlaid onto the global config
    # for this library's extract jobs. None = global settings.
    extract_overrides: dict[str, float] | None = None


class LibraryIn(_LibraryFields):
    name: NonBlankStr
    root_path: NonBlankStr
    change_limit_pct: int | None = Field(default=None, ge=0, le=100)

    _check_extract_overrides = field_validator("extract_overrides")(
        _validate_extract_overrides
    )
    _check_description = field_validator("description")(_clean_description)

    @field_validator("include_globs")
    @classmethod
    def _check_include_globs(cls, v: list[str]) -> list[str]:
        return _validate_globs(v, include=True)

    @field_validator("exclude_globs")
    @classmethod
    def _check_exclude_globs(cls, v: list[str]) -> list[str]:
        return _validate_globs(v, include=False)


class LibraryUpdate(BaseModel):
    """Partial library update (PATCH). Absent fields are left untouched;
    scan_cron/watch_mode/root_path edits are re-validated at the API layer.

    Null rule: an explicit ``null`` is accepted only for the NULLABLE columns
    (``description``, ``scan_cron``, ``native_prefix``, ``share_prefix``,
    ``hash_full_max_bytes``, ``extract_overrides``, ``change_limit_pct`` -- null
    clears them; a blank ``description`` clears it too). Every NOT NULL column, lists
    included, refuses ``null`` with a 422 (``_not_null``): send ``[]`` to clear a
    list, omit the field to leave it unchanged. No null->default coercion."""

    name: NonBlankStr | None = None
    description: str | None = None
    root_path: NonBlankStr | None = None
    enabled_categories: list[str] | None = None
    enabled_groups: list[str] | None = None
    include_globs: list[str] | None = None
    exclude_globs: list[str] | None = None
    enabled_presets: list[str] | None = None
    scan_cron: str | None = None
    watch_mode: bool | None = None
    hash_policy: HashPolicy | None = None
    hash_full_max_bytes: int | None = Field(default=None, gt=0)
    native_prefix: str | None = None
    share_prefix: str | None = None
    ocr_enabled: bool | None = None
    chunking_enabled: bool | None = None
    expose_gps: bool | None = None
    count_pruned_files: bool | None = None
    change_limit_pct: int | None = Field(default=None, ge=0, le=100)
    verify_files: bool | None = None
    extract_overrides: dict[str, float] | None = None
    enabled: bool | None = None

    _check_extract_overrides = field_validator("extract_overrides")(
        _validate_extract_overrides
    )
    _check_description = field_validator("description")(_clean_description)

    @field_validator(
        "name",
        "root_path",
        "enabled_categories",
        "enabled_groups",
        "include_globs",
        "exclude_globs",
        "enabled_presets",
        "watch_mode",
        "hash_policy",
        "ocr_enabled",
        "chunking_enabled",
        "expose_gps",
        "count_pruned_files",
        "enabled",
        mode="before",
    )
    @classmethod
    def _not_null(cls, v):
        # Only runs when the field was SENT (defaults are not validated): an
        # explicit null would hit the NOT NULL column as an IntegrityError.
        if v is None:
            raise ValueError("may not be null; omit the field to leave it unchanged")
        return v

    @field_validator("include_globs")
    @classmethod
    def _check_include_globs(cls, v: list[str] | None) -> list[str] | None:
        return _validate_globs(v, include=True)

    @field_validator("exclude_globs")
    @classmethod
    def _check_exclude_globs(cls, v: list[str] | None) -> list[str] | None:
        return _validate_globs(v, include=False)


class LastScan(BaseModel):
    """Most-recent ScanRun for a library (FIX-10).

    Sourced per-library directly from ``scan_runs`` (a DISTINCT ON query in
    ``GET /libraries``), so it survives worker/process restarts and redeploys and
    is NOT filtered out of the capped, global ``GET /scans`` feed. Terminal
    non-``finished`` states (``failed``/``stopped``/``cancelled``) are included so
    the Admin UI shows a failed last scan rather than "never ran"; the counts are
    lifted from ``ScanRun.stats`` when present (cheap -- already loaded).

    ``LibraryOut.last_scan`` is the newest FULL run (``rel_path`` null) and
    ``LibraryOut.last_scoped_scan`` the newest scoped one (B10) — a hot-folder
    run's counts and files/s are not comparable with a full walk."""

    id: uuid.UUID
    # null for a full run; the scanned subtree/file for a scoped run.
    rel_path: str | None = None
    # Why a failed run failed, when recorded: ``stats.error`` (crash handler,
    # stalled reaper, trigger_scan's pre-defer reap) and ``stats.reconcile_note``
    # (orphan reconciler). Both null when nothing was recorded (B11).
    error: str | None = None
    reconcile_note: str | None = None
    started_at: datetime
    finished_at: datetime | None = None
    status: str
    seen: int | None = None
    new: int | None = None
    changed: int | None = None
    missing: int | None = None
    # Files the walk enumerated but did NOT ingest, so `seen + excluded` = files
    # enumerated. Split by cause so a surprising gap between an OS folder count
    # and the library total is explainable: `excluded_gate` = the library's
    # category/group selection rejected it, `excluded_filtered` = the exclusion
    # spec (presets / exclude_globs / hidden dotfiles) did. `pruned_dirs` and
    # `permission_denied` are directories whose CONTENTS were never enumerated at
    # all — non-zero means the file accounting is a lower bound.
    excluded: int | None = None
    excluded_gate: int | None = None
    excluded_filtered: int | None = None
    pruned_dirs: int | None = None
    permission_denied: int | None = None
    bytes_seen: int | None = None
    # Files inside pruned subtrees. Only meaningful when ``pruned_counted`` is
    # true (the library's ``count_pruned_files`` opt-in); otherwise pruned trees
    # are never enumerated, this stays 0, and ``seen + excluded`` is a LOWER
    # BOUND on the files present on disk.
    pruned_files: int | None = None
    pruned_counted: bool | None = None
    # Capped SAMPLE of pruned directory paths, so the UI can name the culprits
    # (".git", ".venv") rather than reporting an opaque count.
    pruned_paths: list[str] | None = None
    # Roadmap §17: this run's own walk throughput plus the library's rolling
    # median over recent finished FULL scans (30-day window), so the UI can
    # flag "this scan was slower than usual" from real history instead of a
    # guess. ``throughput_runs`` is how many runs back the median (a median of
    # 1-2 runs is noise — the UI only badges at >=3).
    files_per_s: float | None = None
    median_files_per_s: float | None = None
    throughput_runs: int = 0


class LibraryOut(_LibraryFields):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    enabled: bool
    created_at: datetime
    # P5-T4: non-null on a library whose content is owned by a remote agent
    # (replicated in, never centrally scanned). Lets the UI/API distinguish an
    # agent-owned library from a locally-scanned one (its scan controls are
    # rejected server-side). NULL for an ordinary central-scanned library.
    source_agent_id: uuid.UUID | None = None
    # Agent-owned annotation (GET /libraries): the owning agent's console
    # identity + freshness, so the Admin page can show a truthful "last sync"
    # for replicated libraries — central never scans them, so `last_scan` is
    # rightly empty and the agent's replication heartbeat (`last_seen_at`) /
    # reconcile watermark are the honest equivalents. All null for central
    # libraries (and on the single-library GET, which no console list uses).
    agent_name: str | None = None
    agent_status: str | None = None
    agent_last_seen_at: datetime | None = None
    agent_last_reconcile_at: datetime | None = None
    # FIX-10: most-recent FULL scan pulled straight from scan_runs (survives
    # redeploy); B10: the newest scoped (hot-folder/targeted) run rides apart.
    last_scan: LastScan | None = None
    last_scoped_scan: LastScan | None = None
    # OPS-T7: the EFFECTIVE user-facing share prefix + where it came from.
    # ``share_prefix`` above stays the raw manual override (NULL = unset); these
    # two are computed at read time (filearr.share_map.effective_library_share):
    # a manual prefix wins ("manual"); else the deploy mount map covering the
    # library root supplies one ("mount-map"); else none. Auto-populated so the
    # operator never hand-maintains share_prefix, and stays live across remaps.
    share_prefix_effective: str | None = None
    share_prefix_source: Literal["manual", "mount-map", "none"] = "none"
    # UI-T15: the Windows-UNC counterpart of ``share_prefix_effective`` (or None
    # when the location has no UNC form: any non-SMB scheme or a POSIX mount).
    # ``share_prefix_effective`` stays the URL-ish form; clients pick per the
    # viewer's OS (see frontend lib/osFormat.ts).
    share_unc_effective: str | None = None


class PresetOut(BaseModel):
    """One preset bundle (P2-T5). ``patterns`` are gitignore-style exclude lines;
    ``default_enabled`` marks a shipped-on bundle (only ``hidden_dotfiles`` today);
    ``caveat`` is surfaced in the Admin UI next to the toggle."""

    name: str
    label: str
    patterns: list[str]
    default_enabled: bool
    caveat: str | None = None
    #: P2-T7: builtins come from code and are fork-not-mutate; customs are editable.
    builtin: bool = True
    #: P8 M12: a custom bundle's edit counter — send it back as the PATCH
    #: ``if_version`` precondition. ``None`` for builtins (never editable).
    version: int | None = None


class PresetsResponse(BaseModel):
    """``GET /api/v1/presets`` payload: all preset bundles."""

    presets: list[PresetOut]
class ScanPathIn(BaseModel):
    """Create a scan_paths row (P2-T6 hot folder). ``rel_path`` is relative to
    the library root ('' = whole library); ``scan_cron``/``watch_mode`` are
    NULL-inherits-from-library overrides. rel_path is normalized + traversal-
    checked at the API layer (security)."""

    rel_path: str = ""
    scan_cron: str | None = None
    watch_mode: bool | None = None
    enabled: bool = True


class ScanPathUpdate(BaseModel):
    """Partial update of a scan_paths row. Absent fields untouched; explicit null
    clears (NULL-inherits). Validated with ``model_fields_set`` discipline."""

    rel_path: str | None = None
    scan_cron: str | None = None
    watch_mode: bool | None = None
    enabled: bool | None = None


class TargetedScanIn(BaseModel):
    """W9 targeted rescan request. ``path`` is a rel_path under the library root
    (a file OR a directory; ``''`` = the whole library, same as a normal scan);
    it is normalized + traversal-checked at the API layer (security). ``recursive``
    is ignored when ``path`` resolves to a file."""

    path: str = ""
    recursive: bool = True


class ScanPathOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    library_id: uuid.UUID
    rel_path: str
    scan_cron: str | None
    watch_mode: bool | None
    enabled: bool
    created_at: datetime


class ItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    library_id: uuid.UUID
    # W8-B taxonomy classification (authoritative; the media_type enum is gone).
    file_category: str | None = None
    file_group: str | None = None
    status: str
    path: str
    rel_path: str
    native_path: str | None = None  # native_prefix + rel_path, when configured
    # Library context for UI-T12 breadcrumbs / open-location links. Composed
    # server-side (the item row alone has only library_id).
    library_name: str | None = None
    library_share_prefix: str | None = None
    # UI-T15: Windows-UNC counterpart of ``library_share_prefix`` (None when the
    # location has no UNC form). The UI appends rel_path to whichever the viewer's
    # OS prefers; API consumers pick the field their target system needs.
    library_share_unc: str | None = None
    filename: str
    extension: str | None
    size: int
    mtime: datetime
    # Content-identity hashes (P4-T11: the Raw tab surfaces every stored column).
    quick_hash: str | None = None
    content_hash: str | None = None
    # §27 filesystem identity (nullable: NULL on rows scanned before it shipped
    # and on agent rows not reported again since). nlink>1 + shared (dev,inode) = a hardlink
    # group; symlink_target non-NULL = a symlink (never hashed/extracted).
    nlink: int | None = None
    inode: int | None = None
    dev: int | None = None
    symlink_target: str | None = None
    title: str | None
    year: int | None
    external_ids: dict[str, Any]
    # ``metadata`` (extracted) and ``user_metadata`` (edits) stay SEPARATE and
    # UNMERGED — the API never exposes only the effective overlay (invariant 2).
    # validation reads the ORM attribute `metadata_` (SQLAlchemy reserves
    # `.metadata` for its registry!); serialization emits "metadata".
    metadata_: dict[str, Any] = Field(
        validation_alias=AliasChoices("metadata_", "metadata"),
        serialization_alias="metadata",
    )
    user_metadata: dict[str, Any]
    tags: list[str]
    # Lifecycle columns, also surfaced verbatim by the Raw tab.
    first_seen: datetime
    last_seen: datetime
    deleted_at: datetime | None = None
    sidecar_of: uuid.UUID | None = None
    # P4-T7 provenance columns (also surfaced verbatim by the Raw tab). All
    # nullable/v1-inert: the two agent columns stay NULL under local-only
    # scanning; policy_version carries the library scan-config fingerprint at last
    # extract.
    source_agent_id: uuid.UUID | None = None
    replication_seq: int | None = None
    policy_version: str | None = None
    # P10-T3: the instant an agent last confirmed this agent-hosted item exists /
    # is unchanged (NULL = never verified). Drives the item-detail "last verified"
    # freshness line for agent-owned items.
    last_verified_at: datetime | None = None
    # P10-T11/T12: the effective network-open location for this item and where it
    # was resolved from, computed at display time via the frozen precedence
    # (agent hint > agent_share_maps mapping > library share_prefix). Both NULL
    # when no location applies (no fabricated link). ``share_source`` is one of
    # "agent_hint" | "mapping" | "library". FROZEN cross-agent contract (the UI
    # renders these) — do not rename.
    share_url: str | None = None
    share_source: str | None = None

class ItemPatch(BaseModel):
    """Partial update. Absent = untouched, explicit null = clear, arrays replace."""

    title: str | None = None
    year: int | None = None
    tags: list[str] | None = None
    user_metadata: dict[str, Any] | None = None
    external_ids: dict[str, Any] | None = None


class MetadataProfileFieldOut(BaseModel):
    """One field's declared shape within a profile (P4-T1). Mirrors the stored
    ``metadata_profiles.schema`` entry: type + display/faceting hints."""

    type: str
    label: str
    required: bool = False
    facetable: bool = False
    sortable: bool = False


class MetadataProfileOut(BaseModel):
    """``GET /api/v1/metadata-profiles`` row: a code-shipped, ``file_category``-keyed
    schema (P4-T1; W8-B re-keyed off the removed MediaType). ``fields`` is the
    FieldSpec projection keyed by field name; read-only (profiles are code-owned)."""

    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    file_category: str
    version: int
    created_at: datetime
    # The stored ``schema`` JSONB, exposed as ``fields`` (``schema`` shadows a
    # pydantic BaseModel helper; ``fields`` is the clearer public name).
    fields: dict[str, MetadataProfileFieldOut] = Field(
        validation_alias=AliasChoices("fields", "schema_", "schema"),
    )


class CustomFieldIn(BaseModel):
    """Create an admin-defined custom field (P4-T3, admin scope).

    ``name`` is normalised + reserved-collision-checked at the API layer
    (``custom_fields.normalize_field_name``); ``data_type`` must be in the table
    vocabulary (``custom_fields.CUSTOM_FIELD_TYPES``). ``library_ids`` empty =
    all libraries (R1); ``applies_to`` empty = all media types. ``required`` is a
    display-only hint in v1 (R3 — no write-path enforcement)."""

    name: str
    label: str
    data_type: str
    select_options: list[str] | None = None
    applies_to: list[str] = Field(default_factory=list)
    library_ids: list[uuid.UUID] = Field(default_factory=list)
    facetable: bool = False
    sortable: bool = False
    required: bool = False


class CustomFieldUpdate(BaseModel):
    """Partial update (PATCH, P4-T3). ``label`` / applicability
    (``applies_to`` / ``library_ids``) / ``select_options`` / ``facetable`` /
    ``sortable`` / ``required`` are mutable. ``name`` and ``data_type`` are
    IMMUTABLE — they are present here ONLY so an attempted edit is caught and
    rejected with a clear 422 (a rename/retype would orphan or misinterpret
    existing ``user_metadata`` values), never silently dropped as unknown."""

    label: str | None = None
    select_options: list[str] | None = None
    applies_to: list[str] | None = None
    library_ids: list[uuid.UUID] | None = None
    facetable: bool | None = None
    sortable: bool | None = None
    required: bool | None = None
    name: str | None = None       # immutable — rejected if present
    data_type: str | None = None  # immutable — rejected if present


class CustomFieldOut(BaseModel):
    """One ``custom_fields`` row (P4-T3)."""

    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    name: str
    label: str
    data_type: str
    select_options: list[str] | None = None
    applies_to: list[str]
    library_ids: list[uuid.UUID]
    facetable: bool
    sortable: bool
    required: bool
    created_at: datetime


class SearchHit(BaseModel):
    id: str
    file_category: str | None = None
    file_group: str | None = None
    title: str | None = None
    filename: str | None = None
    path: str | None = None
    year: int | None = None
    tags: list[str] = Field(default_factory=list)
    extension: str | None = None
    size: int | None = None


class SearchResponse(BaseModel):
    hits: list[dict[str, Any]]
    total: int
    facets: dict[str, dict[str, int]] = Field(default_factory=dict)
    # P3-T4: per-numeric-facet min/max as reported by Meili ``facetStats`` (keyed
    # by field name -> {"min": float, "max": float}). Drives the size/mtime range
    # sliders; empty when the engine returns no stats (e.g. no matching docs).
    facet_stats: dict[str, dict[str, float]] = Field(default_factory=dict)
    next_cursor: str | None = None
    # True on the last reachable page of a result set larger than the paging
    # ceiling (FILEARR_MEILI_MAX_TOTAL_HITS): more matches exist but cannot be
    # paged to; the client should ask for a narrower query.
    truncated: bool = False


class FederatedHit(BaseModel):
    """One hit of a federated multi-search, labelled with where it came from (R8).

    ``source`` is the LOGICAL index name (``items`` | ``passages``) rather than the
    raw Meili uid, because the uid is deployment-configurable
    (``FILEARR_MEILI_INDEX``) and must not leak into a public contract.
    ``item_id`` is the catalog item every hit resolves to — for an ``items`` hit it
    is the document id, for a ``passages`` hit it is the ``item_id`` the chunk
    document already carries, so a caller never has to issue a per-hit lookup."""

    source: str
    item_id: str | None = None
    score: float | None = None
    fields: dict[str, Any] = Field(default_factory=dict)


class FederatedSearchResponse(BaseModel):
    """Merged, single-ranked result list across the item and passage indexes (R8).

    ``hits`` is ONE list ordered by Meilisearch's federated ranking, not two lists
    the caller has to interleave. ``facets_by_index`` carries Meili's
    ``facetsByIndex`` block keyed by the LOGICAL index name."""

    hits: list[FederatedHit]
    total: int
    limit: int
    offset: int
    #: Logical index names actually queried — ``passages`` is absent when the
    #: chunks index does not exist yet (chunking is a per-library opt-in).
    indexes: list[str] = Field(default_factory=list)
    facets_by_index: dict[str, dict[str, Any]] = Field(default_factory=dict)


class ScanOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    library_id: uuid.UUID
    started_at: datetime
    finished_at: datetime | None
    status: str
    stats: dict[str, Any]
    # Scan scope: null = a full-library run; a rel_path = a scoped (hot-folder /
    # targeted) run over that subtree or file (B9).
    rel_path: str | None = None


class FailingItem(BaseModel):
    """One item that failed metadata extraction (T11). ``error`` is sanitized.

    ``kind`` classifies the failure: ``dependency`` (module missing from the
    image — a deployment bug), ``guard`` (intentional resource ceiling),
    ``corrupt`` (the file's own bytes), ``error`` (I/O/unexpected; also the
    fallback for rows recorded before classification existed).
    """

    id: uuid.UUID
    rel_path: str
    error: str
    kind: str = "error"


class FailedJob(BaseModel):
    """A recently-failed Procrastinate job (T11, read-only). ``error`` /
    ``traceback`` are the sanitized message + capped traceback the §18
    ``joberrors`` worker middleware recorded for the job's newest failed
    attempt; null for jobs that failed before the middleware existed."""

    id: str
    queue: str
    task: str
    status: str
    attempts: int | None = None
    retry_cap: int | None = None  # FIX-12: genuine-failure retry budget for attempts/cap
    scheduled_at: str | None = None
    attempted_at: str | None = None
    error: str | None = None
    traceback: str | None = None


class FailedJobPage(BaseModel):
    """Paginated failed-Procrastinate-jobs response (FIX-8). ``total`` is the full
    failed-row count so the UI can render a real pager; ``items`` is the requested
    page (capped at 100 server-side)."""

    items: list[FailedJob]
    total: int
    limit: int
    offset: int


class TreeFolder(BaseModel):
    """One immediate child folder in a browse listing (UI-T12). ``item_count`` is
    the number of browsable (non-sidecar, non-trashed) items anywhere beneath the
    folder subtree; ``missing_count`` of them are gone from the disk."""

    name: str
    item_count: int
    missing_count: int


class TreeItem(BaseModel):
    """One file whose containing directory IS the browsed path (search-hit-like).
    Sidecars are never listed (they follow their parent)."""

    id: uuid.UUID
    rel_path: str
    filename: str
    file_category: str | None = None
    file_group: str | None = None
    size: int
    title: str | None = None
    year: int | None = None
    #: ``active``, or ``missing`` when the last scan did not find it.
    status: str
    mtime: datetime


class FileOnlyHere(BaseModel):
    id: uuid.UUID
    rel_path: str
    size: int


class FolderCopiesResponse(BaseModel):
    """``GET /libraries/{id}/folder-copies``: how much of a folder, subfolders included,
    exists outside it too. ``files`` = ``copied`` + ``only_here`` + ``not_compared``."""

    files: int
    copied: int
    #: Of ``copied``: large files compared in three places, not in full.
    copied_by_samples: int
    #: Without a checksum: links, .nfo files, posters, files not read yet.
    not_compared: int
    only_here: int
    only_here_bytes: int
    #: The largest of ``only_here``, at most 100.
    largest_only_here: list[FileOnlyHere]


class TreeResponse(BaseModel):
    """``GET /libraries/{id}/tree`` payload: the immediate child folders plus the
    files directly in ``path`` (paginated). ``path`` is the normalized rel_path
    that was browsed ('' = library root)."""

    library_id: uuid.UUID
    library_name: str
    path: str
    folders: list[TreeFolder]
    folders_total: int
    folders_offset: int
    items: list[TreeItem]
    total_items: int
    #: Of ``total_items``: gone from the disk.
    missing_items: int


# --------------------------------------------------------------------------- #
# P3-T10 — duplicate awareness (copy counts + copy listing)                   #
# --------------------------------------------------------------------------- #
class ItemCopy(BaseModel):
    """One OTHER copy of an item (same content). ``native_path`` resolves through
    the owning library's ``native_prefix`` (invariant 3) for the copy-path action;
    it is null when the library maps no native prefix (the container ``path`` is
    then the copy-path fallback)."""

    id: uuid.UUID
    library_id: uuid.UUID
    library_name: str | None = None
    rel_path: str
    path: str
    native_path: str | None = None
    size: int
    last_seen: datetime


class CopiesResponse(BaseModel):
    """``GET /items/{id}/copies``. ``count`` is the FULL group size INCLUDING this
    item (so the badge reads "N copies"); ``copies`` lists the OTHER members only
    (self excluded), capped at ``COPIES_CAP``. ``match`` records which grouping
    key identified the copies (``content_hash`` or the ``quick_hash`` + ``size``
    fallback when no content hash exists), or ``none`` when the item has no usable
    hash and thus no copies."""

    id: uuid.UUID
    count: int
    match: str
    capped: bool
    copies: list[ItemCopy] = Field(default_factory=list)


class CopyCountsRequest(BaseModel):
    """``POST /items/copy-counts`` body: the search-result item ids to badge in ONE
    round trip. Capped at 200 (a search page never shows more) so the single
    grouped aggregate stays cheap and un-abusable."""

    ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)


# --------------------------------------------------------------------------- #
# P3-T14 — timeline (date histogram over mtime)                               #
# --------------------------------------------------------------------------- #
class TimelineBucket(BaseModel):
    """One histogram bar. ``start_epoch``/``end_epoch`` are the half-open
    [start, end) mtime window (epoch seconds) the bar covers, so clicking it maps
    to ``mtime_gte=start_epoch`` + ``mtime_lte=end_epoch - 1`` on ``/search``.
    ``start`` is the ISO-8601 bucket start for display/labels."""

    start: datetime
    start_epoch: int
    end_epoch: int
    count: int


class TimelineResponse(BaseModel):
    """``GET /stats/timeline``. ``buckets`` are the month/year bars (ascending);
    ``invalid_count`` is the number of items whose mtime is more than 48h in the
    future (FIX-3 suspect timestamps), surfaced as a SEPARATE bar. Clicking that
    bar filters ``mtime_gte=invalid_mtime_gte`` (i.e. mtime strictly beyond the
    48h future-skew window)."""

    bucket: str
    library: uuid.UUID | None = None
    buckets: list[TimelineBucket] = Field(default_factory=list)
    invalid_count: int = 0
    invalid_mtime_gte: int


class LibraryStatsRow(BaseModel):
    """Per-library catalog footprint (``GET /stats/libraries``). ``file_count``/
    ``total_bytes`` cover ``status='active'`` items (what the catalog currently
    tracks on disk); ``sidecar_count`` is the subset of those that are linked
    sidecars (hidden from default search but still real files); ``missing_count``
    and ``trashed_count`` are the tombstoned tails awaiting purge."""

    library_id: uuid.UUID
    name: str
    is_agent: bool = False
    file_count: int = 0
    total_bytes: int = 0
    sidecar_count: int = 0
    missing_count: int = 0
    trashed_count: int = 0
    #: Change since ``growth_since`` (30 days ago, or the first stored day). NULL: no
    #: history yet, or the caller sees only a part of the library.
    growth_since: date | None = None
    growth_files: int | None = None
    growth_bytes: int | None = None


class LibraryStatsResponse(BaseModel):
    """``GET /stats/libraries`` — one row per library plus catalog-wide totals
    (actives only, matching the per-row ``file_count``/``total_bytes``)."""

    libraries: list[LibraryStatsRow] = Field(default_factory=list)
    total_files: int = 0
    total_bytes: int = 0

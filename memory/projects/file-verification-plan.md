# File Re-verification Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A nightly, time-boxed job re-reads files in libraries that have "Check file contents" switched on and reports files whose contents changed while size and modified date did not.

**Architecture:** New module `backend/filearr/file_check.py` holds the per-file logic (pure-ish, testable) and the run loop; a maintenance task in `worker.py` calls it. Mismatches go to a new `damaged_files` table, surfaced by a health check and a seeded system alert rule, cleared from the Health page.

**Tech Stack:** FastAPI, SQLAlchemy 2 async, Alembic, Procrastinate, xxhash, Svelte 5, Playwright.

**Spec:** `memory/projects/file-verification.md`

## Global Constraints

- `libraries.verify_files` boolean, server default false. Agent libraries (`source_agent_id` set) are never checked and the switch is hidden for them.
- Maintenance key `verify_files`, title "Check file contents", category `integrity`, default cron `0 1 * * *`, editable.
- Config: `verify_hours: float = 3.0` (`FILEARR_VERIFY_HOURS`), `verify_rate_mbps: float = 50.0` (`FILEARR_VERIFY_RATE_MBPS`, 0 = unthrottled).
- Order: `items.last_verified_at NULLS FIRST, id`. Active items, `symlink_target IS NULL`, any size.
- Checksum = `extract.full_hash` (xxh3-128, 32 hex). A stored 16-hex value compares against xxh3-64 (`extract.full_hashes_migration`) and is upgraded to the 128-bit value on a match.
- Skipped in maintenance mode (`maintmode.is_active_standalone()`), like `backfill_content_hashes`.
- Alert event `file_damage`, rule name `System: changed file contents`, seeded disabled like the others.
- Audit event `DAMAGED_FILES_CHECKED = "damaged_files_checked"`.
- Copy: plain words, sentence case. "Check file contents" (library switch and job), "Changed file contents" (health check title), "Mark as checked".
- New migration down_revision `e7c1a9d05b32`; bump `HEAD` in `backend/tests/test_migration.py`.
- Never commit inside `async for` over a stream: collect ids, then per-chunk transactions.

## Review Focus

- A file edited by a tag editor that preserves mtime and size → reported once; "Mark as checked" accepts it and it is not reported again on the next round. (Task 4 test `test_mark_checked_accepts_new_contents`.)
- A file changed between the id query and the read (scan or extract rewrote `content_hash` meanwhile) → no false report: the update is guarded by the stored hash read at load time. (Task 2 test `test_hash_rewritten_meanwhile_is_not_damage`.)
- A multi-GB file when the window ends mid-read → read stops, item not stamped, run ends inside the window. (Task 2 test `test_deadline_stops_mid_file`.)
- File gone or unreadable → skipped, not reported, not stamped (the scan tombstones it). (Task 2 test `test_unreadable_is_skipped`.)
- A library switched off while open warnings exist → its open rows stop showing on Health. (Task 4 test `test_switched_off_library_hidden`.)

---

### Task 1: Schema, settings and the library switch (API)

**Files:**
- Modify: `backend/filearr/models.py` (Library: `verify_files`; new `DamagedFile`; Item index)
- Create: `backend/alembic/versions/20261217_<rev>_damaged_files.py`
- Modify: `backend/filearr/config.py` (after `hash_backfill_rate_mbps`)
- Modify: `backend/filearr/schemas.py` (LibraryOut/Create/Update: `verify_files: bool` / `bool | None`)
- Modify: `backend/filearr/api/libraries.py` if create/update copies fields explicitly; reject `verify_files=true` on an agent library with 422 "Agent libraries are checked by their agent."
- Test: `backend/tests/test_file_check.py`, `backend/tests/test_migration.py`

**Interfaces:**
- Produces: `Library.verify_files: bool`; `DamagedFile(id uuid pk uuidv7, item_id FK items CASCADE, library_id FK libraries CASCADE, rel_path text, stored_hash text, found_hash text, found_at timestamptz default now(), checked_at timestamptz null, checked_by text null)`, partial unique index `uq_damaged_files_open (item_id) WHERE checked_at IS NULL`; index `ix_items_verify_order (library_id, last_verified_at NULLS FIRST, id)`.

- [ ] Step 1: tests `test_library_verify_files_roundtrip` (PATCH true → GET shows true; default false) and `test_agent_library_refuses_verify_files` (422). Run → fail.
- [ ] Step 2: model, migration, schemas, API. Alembic drift check clean against fresh postgres:18; bump `HEAD`.
- [ ] Step 3: run tests → pass. Commit `libraries: add the check-file-contents switch`.

### Task 2: Per-file check and the run loop

**Files:**
- Create: `backend/filearr/file_check.py`
- Test: `backend/tests/test_file_check.py`

**Interfaces:**
- Consumes: Task 1 model/config.
- Produces:
  - `read_checksum(path: str, *, rate_bps: float, deadline: float, legacy: bool) -> tuple[str, str | None] | None` — runs in a thread; returns `(xxh3_128, xxh3_64 or None)`, or `None` when `time.monotonic()` passes `deadline` mid-read; throttles to `rate_bps` while reading (sleep per 1 MiB chunk); raises `OSError` as is.
  - `@dataclass Outcome: checked, baseline, matched, damaged, skipped, bytes, round_done (int), round_total (int), stopped (bool)`
  - `async def run(*, hours: float, rate_mbps: float, now: datetime | None = None) -> Outcome`
- Per item (chunks of 200 ids, own transaction each, ids collected first ordered by the constraint order, across all switched-on central libraries):
  - `os.stat`; size or mtime (±1 s, `verify.MTIME_EPSILON`) differ from the row → `skipped`, not stamped.
  - checksum `None` (deadline) → stop the run, `stopped=True`, item not stamped.
  - `OSError` → `skipped`, not stamped.
  - stored NULL → write `content_hash`, stamp, `baseline`.
  - match (128, or 16-hex vs 64 → upgrade) → stamp, `matched`; also close any open `DamagedFile` for the item (`checked_at=now`, `checked_by="matched again"`).
  - mismatch → insert `DamagedFile` ON CONFLICT DO NOTHING on the open index, stamp, `damaged`. Never write `content_hash`.
  - All item writes are `UPDATE ... WHERE id=:id AND content_hash IS NOT DISTINCT FROM :loaded` (Core); 0 rows → treat as skipped, no DamagedFile.
- `round_done/round_total`: count of active items in switched-on libraries with `last_verified_at >= ` the oldest stamp at run start vs all of them (cheap counts at the end).

- [ ] Step 1: tests (tmp files, real DB via `pt.sh`): `test_first_read_stores_baseline`, `test_same_contents_stamps`, `test_changed_contents_reported_hash_kept`, `test_legacy_64bit_checksum_upgraded`, `test_size_or_date_changed_is_skipped`, `test_unreadable_is_skipped`, `test_deadline_stops_mid_file` (rate small, deadline now+0.05 s, 5 MB file → `stopped`, not stamped), `test_hash_rewritten_meanwhile_is_not_damage` (monkeypatch `read_checksum` to change the row's `content_hash` before returning), `test_only_switched_on_central_libraries`, `test_never_checked_first`, `test_match_closes_open_report`. Run → fail.
- [ ] Step 2: implement. Run → pass. Commit `files: re-read file contents and compare checksums`.

### Task 3: Job, alert

**Files:**
- Modify: `backend/filearr/worker.py` (task `filearr.worker.verify_files`, queue `maintenance`, `queueing_lock="verify-files"`, no retry; skips in maintenance mode; returns `Outcome` as dict; when `damaged > 0` calls the emitter)
- Modify: `backend/filearr/maintenance.py` (MaintTaskSpec per Global Constraints; description: "Re-reads files in libraries with Check file contents switched on and compares them with their checksum. Stops after FILEARR_VERIFY_HOURS, reads at most FILEARR_VERIFY_RATE_MBPS. Does nothing when no library is switched on.")
- Modify: `backend/filearr/alerts/ops.py` (`FILE_DAMAGE_EVENT`, `FILE_DAMAGE_RULE_NAME`, seed entry, `async def emit_file_damage(session, *, count: int, libraries: list[str], run_key: str, now: datetime) -> bool`, dedup key per run)
- Test: `backend/tests/test_file_check.py`, `backend/tests/test_alerts_ops.py` (seeded rule list)

- [ ] Step 1: tests `test_job_skips_in_maintenance_mode`, `test_damage_emits_one_alert_per_run` (rule enabled → one event; disabled → none), update the seeded-rules assertion. Run → fail.
- [ ] Step 2: implement. Run → pass. Commit `files: nightly job and alert for changed contents`.

### Task 4: Health check and Mark as checked

**Files:**
- Modify: `backend/filearr/health.py` (`check_damage` → `Check("damage", "Changed file contents", ...)`; one `PROBLEM` finding per library: text `"{n} files in {lib} changed without a new date"`, detail lists up to 5 rel_paths and says "Restore a good copy and the next check clears this, or mark as checked to accept the new contents."; only open rows whose library still has `verify_files` and whose item's `content_hash = stored_hash`; summary when none: "No changed contents found." or, when no library is switched on, "No library is checked." with status ok)
- Modify: `Finding` + `HealthFindingOut`: add `checked_url: str | None`; set it for change warnings too (`/system/change-warnings/{id}/checked`) and for damage (`/system/damaged-files/{library_id}/checked`). Keep `warning_id`.
- Modify: `backend/filearr/api/system.py`: `POST /system/damaged-files/{library_id}/checked` (admin) — for each open row of the library: `items.content_hash := found_hash` where it still equals `stored_hash`; row `checked_at=now, checked_by=<principal name>`; audit `DAMAGED_FILES_CHECKED` with `{library_id, count}`; expire health cache; 204.
- Modify: `backend/filearr/audit.py`.
- Test: `backend/tests/test_file_check.py`

- [ ] Step 1: tests `test_health_lists_damage_per_library`, `test_mark_checked_accepts_new_contents` (then a run over the same file → `matched`, no new row), `test_switched_off_library_hidden`, `test_mark_checked_requires_admin`. Run → fail.
- [ ] Step 2: implement. Run → pass. Commit `health: show and clear changed file contents`.

### Task 5: Console, docs, upgrade note

**Files:**
- Modify: `frontend/src/lib/api.ts` (`verify_files` on library types; `checked_url` on finding; `markFindingChecked(url: string)`)
- Modify: `frontend/src/lib/libraryPayload.ts`, `frontend/src/lib/LibraryEditModal.svelte` (checkbox "Check file contents", hint "Re-reads every file now and then and warns when its contents changed but its date did not. Slow on large libraries."; hidden for agent libraries)
- Modify: `frontend/src/lib/HealthPage.svelte` (button uses `checked_url`)
- Modify: unit tests next to `libraryPayload.ts`; `frontend/e2e/changes.spec.ts` (damage finding shows, Mark as checked removes it — seed via the API/DB helper the spec already uses)
- Docs: `docs-site/operations.md#check-file-contents`, `docs-site/alerts.md` (new rule), `docs-site/upgrades.md#release-check-file-contents`.

- [ ] Step 1: unit/e2e tests. Run → fail.
- [ ] Step 2: implement. Run CI's six frontend steps (`fe.sh`), e2e, docs strict build → pass.
- [ ] Step 3: full backend suite (`full.sh`) → pass. Commit, merge to local main.

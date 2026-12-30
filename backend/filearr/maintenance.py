"""Maintenance-task registry, runtime schedules, and on-demand triggers.

One table of every periodic/on-demand housekeeping task the worker runs, with
enough metadata for the Jobs page to explain each job (tooltip), show its
schedule + next/last run, trigger it on demand, and (for the editable subset)
override its cron or disable it at runtime — no worker restart.

Scheduling model (rides the user-approved T5 pattern): Procrastinate periodic
tasks are import-time static, so runtime-editable schedules CANNOT live in
``@proc_app.periodic`` decorators. The editable tasks instead lose their
static decorator and are deferred by ``filearr.worker.maintenance_tick`` — a
single static 1-minute periodic that evaluates each task's *effective* cron
(operator override from ``maintenance_schedules``, else the registry default)
with the same once-per-occurrence ``schedule.due_occurrence`` consumption
contract the scan scheduler uses. Infrastructure ticks (reaper, monitors,
minutely pumps) keep their static decorators — their cadence is part of their
semantics (``editable=False`` here) — and appear in the registry read-only.

The registry is the single source of truth for WHAT may be triggered by the
``/system/maintenance`` API: unknown keys 404, non-runnable ticks 409.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import bindparam, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from filearr import schedule
from filearr.config import get_settings
from filearr.models import MaintenanceSchedule


class AlreadyQueued(Exception):
    """Raised by :func:`run_now` when the task's queueing lock says a run is
    already queued/executing (surfaces as HTTP 409)."""


async def _table_exists(session: AsyncSession) -> bool:
    """True once the ``maintenance_schedules`` migrations have applied. The
    minutely tick (and the status API) must degrade gracefully in the deploy
    window where the new worker boots BEFORE alembic runs — a periodic task
    hard-failing there pollutes the failed-jobs surface for a race that
    self-heals one migration later (live 2026-07-29)."""
    return (
        await session.execute(
            text(
                "SELECT 1 FROM pg_attribute WHERE NOT attisdropped AND attname = 'timezone'"
                " AND attrelid = to_regclass('maintenance_schedules')"
            )
        )
    ).scalar() is not None


@dataclass(frozen=True)
class MaintTaskSpec:
    key: str            # short API/UI key, e.g. "purge_recycle_bin"
    task_name: str      # full Procrastinate task name
    title: str
    description: str    # operator tooltip: what the job actually does
    category: str       # cleanup | integrity | monitors | system | ondemand
    default_cron: str | None   # None = on-demand only
    queue: str = "maintenance"
    lock: str | None = None    # queueing_lock (must match the task decorator)
    editable: bool = False     # schedule may be overridden / disabled
    runnable: bool = True      # exposed as a "run now" action
    timestamp_arg: bool = True  # task signature takes ``timestamp: int``


_SPECS: tuple[MaintTaskSpec, ...] = (
    # --- cleanup (nightly/hourly purges — schedules editable) ---------------
    MaintTaskSpec(
        key="purge_recycle_bin",
        task_name="filearr.worker.purge_recycle_bin",
        title="Purge recycle bin",
        description=(
            "Deletes the entries of missing files that somebody removed from the "
            "catalog more than FILEARR_RECYCLE_RETENTION_DAYS ago. Entries of files "
            "that are only missing from the disk stay."
        ),
        category="cleanup", default_cron="0 4 * * *", editable=True,
    ),
    MaintTaskSpec(
        key="purge_item_versions",
        task_name="filearr.worker.purge_item_versions",
        title="Purge item versions",
        description=(
            "Prunes item edit-history (version audit) rows older than the "
            "audit retention window so the history table stays bounded."
        ),
        category="cleanup", default_cron="15 4 * * *", editable=True,
    ),
    MaintTaskSpec(
        key="purge_security_events",
        task_name="filearr.worker.purge_security_events",
        title="Purge security events",
        description=(
            "Prunes security-audit events past their retention windows "
            "(login failures on a shorter window than other events)."
        ),
        category="cleanup", default_cron="20 4 * * *", editable=True,
    ),
    MaintTaskSpec(
        key="purge_alert_events",
        task_name="filearr.worker.purge_alert_events",
        title="Purge alert events",
        description="Prunes delivered/expired alert events past retention.",
        category="cleanup", default_cron="45 4 * * *", editable=True,
    ),
    MaintTaskSpec(
        key="purge_report_exports",
        task_name="filearr.worker.purge_report_exports",
        title="Purge report exports",
        description=(
            "Deletes expired export artifacts from disk (the row is kept and "
            "stamped purged) and fails any export stuck running past its "
            "timeout."
        ),
        category="cleanup", default_cron="40 4 * * *",
        lock="purge-report-exports", editable=True,
    ),
    MaintTaskSpec(
        key="purge_job_history",
        task_name="filearr.worker.purge_job_history",
        title="Purge job history",
        description=(
            "Hard-deletes terminal background-job rows past retention "
            "(succeeded: hours window; failed/other: days window) so the job "
            "tables stay small and fast."
        ),
        category="cleanup", default_cron="50 * * * *",
        lock="purge-job-history", editable=True,
    ),
    MaintTaskSpec(
        key="purge_app_logs",
        task_name="filearr.worker.purge_app_logs",
        title="Purge console logs",
        description=(
            "Deletes log-stream rows (the Jobs page Logs panel) past the "
            "retention window, plus a hard row-count trim as a log-storm "
            "backstop."
        ),
        category="cleanup", default_cron="35 4 * * *",
        lock="purge-app-logs", editable=True,
    ),
    MaintTaskSpec(
        key="gc_thumbnails",
        task_name="filearr.tasks.thumbs.gc_thumbnails",
        title="Thumbnail cache GC",
        description=(
            "Deletes orphaned thumbnail files (their item was purged or the "
            "cache entry is stale) and reconciles the cache manifest with "
            "what is actually on disk."
        ),
        category="cleanup", default_cron="30 3 * * *", editable=True,
    ),
    # Category rationale (P9-T4): NEITHER of the two categories the brief
    # offered fits this registry's own rules. ``system`` means the minutely
    # infrastructure ticks whose cadence IS their semantics — fixed, not
    # editable, ``runnable=False`` — and a weekly job an operator may want to
    # move or run by hand is none of those; ``ondemand`` means ``default_cron
    # is None``, but this job's whole point is that it runs unattended. It is a
    # scheduled space-reclamation sweep, which is exactly what ``cleanup``
    # already holds (the retention purges and the thumbnail GC), so it lands
    # here as an editable weekly entry. That also buys the maintenance-mode
    # gate and the runtime-editable schedule for free, since editable+cron
    # tasks are deferred by ``maintenance_tick`` rather than a static decorator.
    MaintTaskSpec(
        key="compact_meili",
        task_name="filearr.worker.compact_meili",
        title="Compact search index",
        description=(
            "Defragments the Meilisearch store when its on-disk size has grown "
            "past FILEARR_MEILI_COMPACTION_THRESHOLD times the size actually "
            "in use — Meili's LMDB never shrinks on its own. Reclaims disk "
            "only: the index is a rebuildable projection, so skipping this is "
            "always safe. Heavy, and needs roughly twice the index size free "
            "while it runs, so it is refused at the critical disk floor."
        ),
        category="cleanup", default_cron="0 6 * * 0",
        lock="compact-meili", editable=True,
    ),
    # --- integrity (reconcilers/sweeps — schedules editable) ----------------
    MaintTaskSpec(
        key="reconcile_meili",
        task_name="filearr.worker.reconcile_meili",
        title="Search-index drift check",
        description=(
            "Compares Postgres truth against the search index and re-syncs "
            "any drifted items. Cheap; the nightly reconcile is the deep "
            "pass."
        ),
        category="integrity", default_cron="7 * * * *",
        lock="reconcile-meili", editable=True,
    ),
    MaintTaskSpec(
        key="taxonomy_upkeep",
        task_name="filearr.worker.taxonomy_upkeep",
        title="Taxonomy upkeep",
        description=(
            "Adopts extensions a software update added to the built-in "
            "taxonomy seed (add-only; your own placements always win) and "
            "reclassifies catalogued items after any taxonomy change — both "
            "watermark-guarded, so a run with nothing to do costs two reads."
        ),
        category="integrity", default_cron="*/15 * * * *",
        lock="taxonomy-upkeep", editable=True,
    ),
    MaintTaskSpec(
        key="nightly_reconcile",
        task_name="filearr.worker.nightly_reconcile",
        title="Nightly deep reconcile",
        description=(
            "Checks every search document against Postgres, re-syncs the ones "
            "that are missing or out of date and removes those without a file. "
            "Rebuilds the whole index only when most of it is out of date."
        ),
        category="integrity", default_cron="30 4 * * *",
        lock="nightly-reconcile", editable=True,
    ),
    MaintTaskSpec(
        key="associate_agent_sidecars",
        task_name="filearr.worker.associate_agent_sidecars",
        title="Agent sidecar association",
        description=(
            "Links sidecar files (.xmp, .nfo, artwork) in agent-replicated "
            "libraries to their parent items so they stay hidden from default "
            "search and the timeline. Central-scanned libraries associate at "
            "scan end; replication also triggers a debounced per-library pass "
            "— this sweep is the safety net for pre-existing data."
        ),
        category="integrity", default_cron="20 5 * * *",
        lock="associate-agent-sidecars", editable=True,
    ),
    MaintTaskSpec(
        key="reap_shadow_indexes",
        task_name="filearr.worker.reap_shadow_indexes",
        title="Reap shadow indexes",
        description=(
            "Drops leftover shadow search indexes abandoned by a crashed "
            "rebuild so they don't accumulate in Meilisearch."
        ),
        category="integrity", default_cron="47 * * * *",
        lock="reap-shadow-indexes", editable=True,
    ),
    MaintTaskSpec(
        key="rehash_small_files",
        task_name="filearr.worker.rehash_small_files",
        title="Re-hash small files",
        description=(
            "Re-enqueues a bounded nightly batch of ≤128 KiB files still "
            "hashed under a superseded algorithm through the normal extract "
            "path. Converges to zero and then no-ops."
        ),
        category="integrity", default_cron="55 4 * * *",
        lock="rehash-small-files", editable=True,
    ),
    # Roadmap §16 (2026-08-19). Opt-in: NO default cron -- streaming full
    # hashes over a network share is sustained I/O an operator should schedule
    # (give it a cron here, or "Run now"). Budget/rate knobs in config.
    MaintTaskSpec(
        key="backfill_content_hashes",
        task_name="filearr.worker.backfill_content_hashes",
        title="Backfill content hashes (network libraries)",
        description=(
            "Streams whole-file content hashes for files in quick-hash-only "
            "(network) libraries that have none, so exact-duplicate detection "
            "and move confirmation work there too. Bounded per run by "
            "FILEARR_HASH_BACKFILL_MAX_BYTES and throttled to "
            "FILEARR_HASH_BACKFILL_RATE_MBPS; skips agent libraries and files "
            "over the hash ceiling. No default schedule -- opt in here."
        ),
        category="integrity", default_cron=None,
        lock="backfill-content-hashes", editable=True,
    ),
    MaintTaskSpec(
        key="verify_files",
        task_name="filearr.worker.verify_files",
        title="Check file contents",
        description=(
            "Re-reads files in libraries with Check file contents switched on and "
            "compares them with their checksum. Stops after FILEARR_VERIFY_HOURS, "
            "reads at most FILEARR_VERIFY_RATE_MBPS. Does nothing when no library is "
            "switched on."
        ),
        category="integrity", default_cron="0 1 * * *",
        lock="verify-files", editable=True,
    ),
    # LDAP-T1: AD/LDAP directory sync — enumerate users/groups and reconcile the
    # SIDs agents pushed in permission snapshots into named identities +
    # group-membership expansion. Default daily off-peak (03:40, clear of the
    # 04:xx purge/rehash window); editable, and a manual "run now" trigger. A
    # no-op unless FILEARR_LDAP_DIRECTORY_SYNC_ENABLED is on.
    MaintTaskSpec(
        key="sync_directory",
        task_name="filearr.worker.sync_directory",
        title="Sync AD/LDAP directory",
        description=(
            "Enumerates the configured AD/LDAP directory (users + groups) and "
            "reconciles the SIDs agents push in permission snapshots into named "
            "identities, so the permission reports attribute an ACE to "
            "DOMAIN\\name (Full Name) and effective-access expands group "
            "membership. Central-only; needs a service bind. No effect unless "
            "FILEARR_LDAP_DIRECTORY_SYNC_ENABLED is set."
        ),
        category="integrity", default_cron="40 3 * * *",
        lock="sync-directory", editable=True,
    ),
    # BK-T3. Category `integrity` rather than `cleanup`: it produces state
    # rather than reclaiming it, and it is the only task here whose failure
    # means an operator has no recovery path. Scheduled nightly by default
    # since review-3 (live: a ~1.7M-item install had run for months with no
    # backup ever taken, because the opt-in was never opted into). Disk-fill
    # safety is in backup.run_backup: the diskguard floor plus a headroom
    # check against the newest bundle's size, and FILEARR_BACKUP_KEEP
    # retention. Operators can move or disable it on the Jobs page.
    MaintTaskSpec(
        key="backup_now",
        task_name="filearr.worker.backup_now",
        title="Back up now",
        description=(
            "Writes a Postgres dump + manifest bundle to {config}/backups, "
            "downloadable from this page. NOT a complete disaster-recovery "
            "backup on its own: a container cannot read the host .env (which "
            "holds FILEARR_SECRET_KEY) or the step-ca volume — copy those "
            "separately, or run scripts/backup.sh on the host, which does "
            "both. Runs nightly by default and skips a run the disk cannot "
            "hold; keeps the newest FILEARR_BACKUP_KEEP bundles."
        ),
        category="integrity", default_cron="10 2 * * *",
        lock="backup-now", editable=True,
    ),
    # --- monitors (fixed 5-minute cadence; run-now allowed) -----------------
    MaintTaskSpec(
        key="reap_stalled_jobs",
        task_name="filearr.worker.reap_stalled_jobs",
        title="Stalled-job reaper",
        description=(
            "Requeues (or fails) jobs orphaned in 'doing' by a dead or "
            "restarted worker, and prunes dead worker rows. The safety net "
            "behind every crash-recovery invariant."
        ),
        category="monitors", default_cron="*/5 * * * *",
        lock="reap-stalled-jobs",
    ),
    MaintTaskSpec(
        key="monitor_disk",
        task_name="filearr.tasks.diskmon.monitor_disk",
        title="Disk-space monitor",
        description=(
            "Checks free space on the config/DB volumes, raises low-space "
            "alerts, and runs emergency thumbnail GC below the critical "
            "threshold."
        ),
        category="monitors", default_cron="*/5 * * * *",
        lock="monitor-disk",
    ),
    MaintTaskSpec(
        key="similar_photos",
        task_name="filearr.worker.similar_photos",
        title="Similar photos",
        description=(
            "Compares photos by their thumbnails for the Similar photos report. Reads "
            "thumbnails for at most FILEARR_SIMILAR_PHOTOS_MINUTES, never the photos."
        ),
        category="integrity", default_cron="15 5 * * *",
        lock="similar-photos", editable=True,
    ),
    MaintTaskSpec(
        key="folder_copies",
        task_name="filearr.worker.folder_copies",
        title="Copied folders",
        description=(
            "Finds folders whose files all exist somewhere else too, for the Copied "
            "folders report. Compares stored checksums; reads no files."
        ),
        category="integrity", default_cron="20 7 * * *",
        lock="folder-copies", editable=True,
    ),
    MaintTaskSpec(
        key="report_results",
        task_name="filearr.worker.report_results",
        title="Stored reports",
        description=(
            "Works out again the reports that take long to open, so that they open at "
            "once. Only reports that somebody has opened. Reads no files."
        ),
        category="integrity", default_cron="40 7 * * *",
        lock="report-results", editable=True,
    ),
    MaintTaskSpec(
        key="library_sizes",
        task_name="filearr.worker.library_sizes",
        title="Library sizes",
        description=(
            "Stores the number of files and the size of each library once a day, for the "
            "growth shown on the Libraries page."
        ),
        category="monitors", default_cron="50 23 * * *",
        lock="library-sizes", editable=True,
    ),
    MaintTaskSpec(
        key="search_alerts",
        task_name="filearr.worker.search_alerts",
        title="Saved search alerts",
        description=(
            "Looks for new files that match the saved searches with an alert, and "
            "reports them through the rule System: saved searches."
        ),
        category="monitors", default_cron="*/10 * * * *",
        lock="search-alerts", editable=True,
    ),
    MaintTaskSpec(
        key="monitor_agents",
        task_name="filearr.tasks.agentmon.monitor_agents",
        title="Agent health monitor",
        description=(
            "Flags agents that have gone offline or whose replication has "
            "stalled, and raises the corresponding alerts."
        ),
        category="monitors", default_cron="*/5 * * * *",
        lock="monitor-agents",
    ),
    MaintTaskSpec(
        key="cleanup_staging_transfers",
        task_name="filearr.worker.cleanup_staging_transfers",
        title="Staging cleanup",
        description=(
            "Reaps expired staged agent-file transfers and abandoned partial "
            "uploads, reclaiming central staging disk."
        ),
        category="monitors", default_cron="*/5 * * * *",
        lock="cleanup-staging-transfers",
    ),
    MaintTaskSpec(
        key="reconcile_report_exports",
        task_name="filearr.worker.reconcile_report_exports",
        title="Export crash reconcile",
        description=(
            "Fails any report export stuck 'running' past its timeout so a "
            "crashed export never blocks its schedule."
        ),
        category="monitors", default_cron="*/10 * * * *",
        lock="reconcile-report-exports",
    ),
    # --- system ticks (minutely infrastructure; not runnable) ---------------
    MaintTaskSpec(
        key="schedule_scans",
        task_name="filearr.worker.schedule_scans",
        title="Scan scheduler tick",
        description=(
            "Evaluates every library's and hot-folder's scan cron each "
            "minute and defers due scans. Its cadence is the cron engine's "
            "clock — fixed by design."
        ),
        category="system", default_cron="* * * * *", runnable=False,
    ),
    MaintTaskSpec(
        key="schedule_report_exports",
        task_name="filearr.worker.schedule_report_exports",
        title="Report-schedule tick",
        description="Evaluates report delivery schedules each minute and defers due exports.",
        category="system", default_cron="* * * * *",
        lock="schedule-report-exports", runnable=False,
    ),
    MaintTaskSpec(
        key="pump_alerts",
        task_name="filearr.worker.pump_alerts",
        title="Alert dispatch pump",
        description="Groups pending alert events and dispatches them to notification channels.",
        category="system", default_cron="* * * * *",
        queue="alerts", lock="pump-alerts", runnable=False,
    ),
    MaintTaskSpec(
        key="expire_agent_commands",
        task_name="filearr.worker.expire_agent_commands",
        title="Agent-command sweep",
        description="Expires past-TTL agent commands and re-queues unacknowledged deliveries.",
        category="system", default_cron="* * * * *",
        lock="expire-agent-commands", runnable=False,
    ),
    MaintTaskSpec(
        key="maintenance_tick",
        task_name="filearr.worker.maintenance_tick",
        title="Maintenance scheduler tick",
        description=(
            "Evaluates the editable maintenance schedules on this page each "
            "minute and defers due tasks (override-aware). Fixed by design."
        ),
        category="system", default_cron="* * * * *",
        lock="maintenance-tick", runnable=False,
    ),
    # --- on-demand (no schedule; trigger from here) -------------------------
    MaintTaskSpec(
        key="rebuild_index",
        task_name="filearr.tasks.index_sync.rebuild_index",
        title="Rebuild search index",
        description=(
            "Rebuilds the entire search index from Postgres into a shadow "
            "index and atomically swaps it live — searches never see a "
            "half-built index. Use after settings/extension-map changes or "
            "suspected deep drift. Heavy: indexes every item."
        ),
        category="ondemand", default_cron=None, queue="index",
        timestamp_arg=False,
    ),
    MaintTaskSpec(
        key="purge_meili_failed_tasks",
        task_name="filearr.worker.purge_meili_failed_tasks",
        title="Clear failed search-index tasks",
        description=(
            "Deletes Meilisearch's record of FAILED tasks for the items index. "
            "Task records are history, not data -- the index is untouched; "
            "this only resets the 'failed Meili tasks' counter on this page "
            "after an incident has been fixed (the counter also shows the "
            "last-24h number separately)."
        ),
        category="ondemand", default_cron=None, timestamp_arg=False,
    ),
    MaintTaskSpec(
        key="embed_missing",
        task_name="filearr.tasks.embed.embed_missing",
        title="Semantic-embedding backfill",
        description=(
            "Queues embedding jobs for items missing a semantic vector, one "
            "bounded batch (FILEARR_EMBED_BACKFILL_BATCH) per run, and skips a "
            "run while the previous batch is still queued. Runs every 10 "
            "minutes so a backlog drains on its own. No-op unless semantic "
            "search is enabled."
        ),
        category="integrity", default_cron="*/10 * * * *", queue="embed",
        editable=True, timestamp_arg=False, lock="embed-missing",
    ),
    MaintTaskSpec(
        key="chunk_missing",
        task_name="filearr.tasks.chunks.chunk_missing",
        title="Chunk documents for RAG",
        description=(
            "Splits documents into passages for LLM retrieval "
            "(retrieve_passages) where that has not happened yet: files that "
            "were there before RAG chunking was switched on for their library, "
            "or whose own job failed. One bounded batch "
            "(FILEARR_CHUNK_BACKFILL_BATCH) per run, skipped while passage "
            "jobs are still queued. No-op while no library has chunking enabled."
        ),
        category="integrity", default_cron="*/10 * * * *", queue="embed",
        editable=True, timestamp_arg=False, lock="chunk-missing",
    ),
    MaintTaskSpec(
        key="check_chunks_index",
        task_name="filearr.tasks.chunks.check_chunks_index",
        title="Passages search-index check",
        description=(
            "Compares the passages search index with the database, adds passages "
            "it lacks and removes those whose file is gone. Writes only the "
            "difference; the vectors are stored, so nothing is embedded again."
        ),
        category="integrity", default_cron="35 5 * * *", queue="embed",
        editable=True, timestamp_arg=False, lock="check-chunks-index",
    ),
    MaintTaskSpec(
        key="rebuild_chunks_index",
        task_name="filearr.tasks.chunks.rebuild_chunks_index",
        title="Rebuild the passages search index",
        description=(
            "Re-projects the Meili chunks index from the doc_chunks table "
            "(disposable-projection invariant). Persisted chunk embeddings "
            "mean a rebuild never re-embeds. The nightly passages check repairs "
            "differences by itself; use this after a change of index settings."
        ),
        category="ondemand", default_cron=None, queue="embed",
        lock="rebuild-chunks-index",
        timestamp_arg=False,
    ),
    MaintTaskSpec(
        key="content_sniff",
        task_name="filearr.worker.content_sniff",
        title="Content-sniff extensionless files",
        description=(
            "Magic-sniffs a bounded prefix of extensionless files still "
            "classified 'other' and reclassifies them by detected content "
            "type (libmagic). No-op unless FILEARR_CONTENT_SNIFF_ENABLED; "
            "processes one bounded batch per run — run again while the "
            "result reports remaining candidates. Agent-hosted files are "
            "skipped (central cannot read them)."
        ),
        category="ondemand", default_cron=None, queue="extract",
        timestamp_arg=False,
    ),
)

MAINT_TASKS: dict[str, MaintTaskSpec] = {s.key: s for s in _SPECS}

#: Tasks the maintenance tick schedules (editable ⇒ no static periodic decorator).
#: BK-T3 widened this from ``s.editable and s.default_cron`` to plain
#: ``s.editable``: ``backup_now`` is editable with NO default cron (unattended
#: backups are opt-in), and under the old predicate an operator could set a cron
#: on the Jobs page, see it stored and displayed, and have it never fire. The
#: tick skips any task whose EFFECTIVE cron is still None, so nothing else
#: changes.
TICK_SCHEDULED: tuple[MaintTaskSpec, ...] = tuple(s for s in _SPECS if s.editable)


# --------------------------------------------------------------------------- #
# Deferral                                                                     #
# --------------------------------------------------------------------------- #


def _deferrer(spec: MaintTaskSpec):
    from filearr.worker import proc_app

    kwargs: dict = {"queue": spec.queue}
    if spec.lock:
        kwargs["queueing_lock"] = spec.lock
    if spec.key in ("rebuild_index", "nightly_reconcile"):
        kwargs["lock"] = "search-index-rebuild"  # index_sync.REBUILD_LOCK
    if spec.key == "embed_missing":
        kwargs["lock"] = "embed-missing"  # as on the task: one run at a time
    if spec.key == "chunk_missing":
        kwargs["lock"] = "chunk-missing"
    if spec.key in ("rebuild_chunks_index", "check_chunks_index"):
        kwargs["lock"] = "chunks-index"  # tasks.chunks.CHUNKS_INDEX_LOCK
    if spec.key in ("verify_files", "similar_photos", "folder_copies", "report_results"):
        kwargs["lock"] = spec.lock
    if spec.key == "rebuild_index":
        kwargs["priority"] = get_settings().index_priority
    elif spec.key in (
        "embed_missing", "chunk_missing", "rebuild_chunks_index", "check_chunks_index"
    ):
        kwargs["priority"] = get_settings().embed_priority
        kwargs["queue"] = get_settings().queue_embed
    return proc_app.configure_task(spec.task_name, **kwargs)


async def _defer_spec(spec: MaintTaskSpec, at: datetime) -> int | None:
    """Defer ``spec`` (procrastinate app already open — worker context)."""
    kwargs = {"timestamp": int(at.timestamp())} if spec.timestamp_arg else {}
    return await _deferrer(spec).defer_async(**kwargs)


async def run_now(key: str) -> int | None:
    """Defer one registry task immediately (API context: opens the app).

    Raises :class:`KeyError` for unknown keys and :class:`AlreadyQueued` when
    the task's queueing lock reports a queued/executing run."""
    import procrastinate

    from filearr.worker import open_pool_if_needed

    spec = MAINT_TASKS[key]
    kwargs = {"timestamp": int(datetime.now(UTC).timestamp())} if spec.timestamp_arg else {}
    try:
        async with open_pool_if_needed():
            return await _deferrer(spec).defer_async(**kwargs)
    except procrastinate.exceptions.AlreadyEnqueued as exc:
        raise AlreadyQueued(str(exc)) from exc


# --------------------------------------------------------------------------- #
# The tick                                                                     #
# --------------------------------------------------------------------------- #


def _zone_of(row: MaintenanceSchedule | None) -> ZoneInfo:
    """The zone a task's time is read in. A changed time keeps the zone it was
    entered in (none stored = UTC, how it was read before zones existed)."""
    if row is not None and row.cron:
        return schedule.resolve_schedule_tz(row.timezone) or ZoneInfo("UTC")
    return schedule.server_zone()


async def run_maintenance_tick(tick: datetime, *, defer=_defer_spec) -> list[str]:
    """Defer every editable maintenance task due at ``tick`` (once per cron
    occurrence, override-aware) and return the fired keys.

    Same consumption contract as the scan scheduler: the occurrence is stamped
    into ``maintenance_schedules.last_cron_fired_at`` and committed BEFORE the
    enqueue, so a given occurrence fires at most once even across duplicate or
    late ticks. A queueing-lock collision (previous run still queued) simply
    skips — the occurrence was consumed; the running job covers it."""
    import procrastinate

    from filearr import maintmode
    from filearr.db import SessionLocal

    # Global maintenance MODE (operator switch) suspends the editable
    # maintenance TASKS too: occurrences are not consumed, so each task fires
    # (collapsed to the latest occurrence) once the mode lifts.
    if await maintmode.is_active_standalone():
        return []

    cap = get_settings().scan_schedule_max_catchup_minutes
    fired: list[str] = []
    async with SessionLocal() as session:
        if not await _table_exists(session):
            return fired  # pre-migration deploy window: skip, self-heals
        rows = {
            r.task_key: r
            for r in (await session.execute(select(MaintenanceSchedule))).scalars()
        }
        for spec in TICK_SCHEDULED:
            row = rows.get(spec.key)
            if row is not None and not row.enabled:
                continue
            cron = (row.cron if row is not None and row.cron else None) or spec.default_cron
            if not cron:
                continue  # opt-in task with no operator schedule yet (BK-T3)
            zone = _zone_of(row)
            if row is not None and not row.cron and (row.timezone or "UTC") != zone.key:
                # The built-in time moved. Seen from the new zone every daily task has
                # an unused time in the past; start counting here instead of running
                # all of them at once.
                row.timezone = zone.key
                row.updated_at = tick
                if row.last_cron_fired_at is not None:
                    row.last_cron_fired_at = tick - timedelta(minutes=1)
                await session.commit()
            last = row.last_cron_fired_at if row is not None else None
            occ = schedule.due_occurrence(cron, tick, last, max_catchup_minutes=cap, tz=zone)
            if occ is None:
                continue
            if row is None:
                row = MaintenanceSchedule(task_key=spec.key, timezone=zone.key)
                session.add(row)
            row.last_cron_fired_at = occ
            await session.commit()
            try:
                await defer(spec, occ)
            except procrastinate.exceptions.AlreadyEnqueued:
                continue
            fired.append(spec.key)
    return fired


# --------------------------------------------------------------------------- #
# Status projection (Jobs page)                                                #
# --------------------------------------------------------------------------- #

_LAST_RUN_SQL = text(
    """
    SELECT DISTINCT ON (j.task_name)
           j.task_name, j.id, j.status,
           (SELECT max(e.at) FROM procrastinate_events e WHERE e.job_id = j.id) AS at,
           (SELECT max(e.at) FROM procrastinate_events e
             WHERE e.job_id = j.id AND e.type = 'started') AS started_at,
           (SELECT max(e.at) FROM procrastinate_events e
             WHERE e.job_id = j.id
               AND e.type IN ('succeeded', 'failed', 'aborted')) AS finished_at
    FROM procrastinate_jobs j
    WHERE j.task_name IN :names
    ORDER BY j.task_name, j.id DESC
    """
).bindparams(bindparam("names", expanding=True))


async def _last_runs(session: AsyncSession, names: list[str]) -> dict[str, dict]:
    """Latest job row per task name from procrastinate history (any status —
    'todo' means queued right now). Empty dict when the schema is absent.
    Bounded by job-history retention: a daily task's last success is visible
    for the 48h succeeded window; failures persist for days."""
    try:
        exists = (
            await session.execute(text("SELECT to_regclass('procrastinate_jobs')"))
        ).scalar()
        if exists is None:
            return {}
        rows = (await session.execute(_LAST_RUN_SQL, {"names": names})).all()
    except Exception:  # noqa: BLE001 - projection must stay total
        return {}
    out: dict[str, dict] = {}
    for task_name, job_id, status, at, started_at, finished_at in rows:
        if at is not None and at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
        if started_at is not None and started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=UTC)
        # Wall time of the LAST attempt. After a retry, max(started) is newer
        # than max(finished) — that attempt is still running, so no duration.
        duration = None
        if (
            started_at is not None
            and finished_at is not None
            and finished_at >= started_at
        ):
            duration = round((finished_at - started_at).total_seconds(), 1)
        out[task_name] = {
            "job_id": job_id,
            "status": status,
            "at": at.isoformat() if at else None,
            "started_at": started_at.isoformat() if started_at else None,
            "duration_seconds": duration,
        }
    return out


#: Tasks whose real work is gated behind an optional feature. Value = the gate
#: name resolved by :func:`_gates` (see /system/features for the full picture).
_GATED_TASKS: dict[str, str] = {
    "embed_missing": "semantic",
    "chunk_missing": "chunking",
    "rebuild_chunks_index": "chunking",
    "content_sniff": "content_sniff",
    "compact_meili": "meili_compaction",
}

#: Operator-facing reason per OFF gate, surfaced as a "will no-op" chip.
_GATE_REASONS: dict[str, str] = {
    "semantic": (
        "semantic search is disabled (FILEARR_SEMANTIC_ENABLED) — this task "
        "will no-op"
    ),
    "chunking": (
        "no library has RAG chunking enabled — this task will no-op"
    ),
    "content_sniff": (
        "content sniffing is disabled (FILEARR_CONTENT_SNIFF_ENABLED) — this "
        "task will no-op"
    ),
    "meili_compaction": (
        "search-index compaction is disabled (FILEARR_MEILI_COMPACTION_ENABLED) "
        "— this task will no-op"
    ),
}


async def _gates(session: AsyncSession) -> dict[str, bool]:
    """Current on/off state of every feature gate referenced by _GATED_TASKS.

    Deliberately cheap: a handful of settings reads plus ONE existence probe for a
    chunking-enabled library (EXISTS, not COUNT — the Jobs page polls this).
    Procrastinate persists no task return value, so a run's own "skipped"
    reason can never be replayed; this deterministic pre-flight is what the UI
    shows instead."""
    from filearr.models import Library

    settings = get_settings()
    chunking = (
        await session.execute(
            select(Library.id).where(Library.chunking_enabled.is_(True)).limit(1)
        )
    ).first() is not None
    return {
        "semantic": settings.semantic_enabled,
        "chunking": chunking,
        "content_sniff": settings.content_sniff_enabled,
        "meili_compaction": settings.meili_compaction_enabled,
    }


async def maintenance_status(session: AsyncSession) -> list[dict]:
    """The full registry joined with overrides + last-run history, in registry
    order — one row per task, ready for the Jobs page.

    Tasks whose optional feature is currently OFF also carry a ``gate``
    ``{"enabled": False, "reason": ...}``; the key is ABSENT when the task
    would really do work, so the UI can render the warning unconditionally."""
    now = datetime.now(UTC)
    gates = await _gates(session)
    rows: dict[str, MaintenanceSchedule] = {}
    if await _table_exists(session):
        rows = {
            r.task_key: r
            for r in (await session.execute(select(MaintenanceSchedule))).scalars()
        }
    last = await _last_runs(session, [s.task_name for s in _SPECS])
    out: list[dict] = []
    for spec in _SPECS:
        row = rows.get(spec.key) if spec.editable else None
        enabled = row.enabled if row is not None else True
        cron = (row.cron if row is not None and row.cron else None) or spec.default_cron
        zone = _zone_of(row) if spec.editable else ZoneInfo("UTC")
        next_at = (
            schedule.next_occurrence(cron, now, tz=zone)
            if cron and enabled
            else None
        )
        gate = _GATED_TASKS.get(spec.key)
        gate_off = gate is not None and not gates.get(gate, True)
        out.append(
            {
                "key": spec.key,
                "title": spec.title,
                "description": spec.description,
                "category": spec.category,
                "queue": spec.queue,
                "cron": cron,
                "default_cron": spec.default_cron,
                # Its clock has not been set to this zone yet: nothing can be overdue.
                "settling": spec.editable and not (row and row.cron)
                and ((row and row.timezone) or "UTC") != zone.key,
                # The zone ``cron`` is read in, and the one a new time would get.
                "timezone": zone.key,
                "server_timezone": schedule.server_zone().key,
                "changed_at": row.updated_at if row is not None else None,
                "overridden": bool(row is not None and row.cron),
                "enabled": enabled,
                "editable": spec.editable,
                "runnable": spec.runnable,
                "next_run_at": next_at.isoformat() if next_at else None,
                "last_run": last.get(spec.task_name),
                **(
                    {"gate": {"enabled": False, "reason": _GATE_REASONS[gate]}}
                    if gate_off
                    else {}
                ),
            }
        )
    return out


async def set_schedule(
    session: AsyncSession,
    key: str,
    *,
    cron: str | None = None,
    set_cron: bool = False,
    enabled: bool | None = None,
) -> None:
    """Upsert one editable task's override row. ``set_cron=True`` with
    ``cron=None`` resets to the registry default. Cron validation happens at
    the API boundary (``schedule.validate_cron``)."""
    row = await session.get(MaintenanceSchedule, key)
    if row is None:
        row = MaintenanceSchedule(task_key=key)
        session.add(row)
    if set_cron:
        row.cron = cron.strip() if cron else None
        # Reset to the built-in time: the next tick sets the zone and starts counting.
        row.timezone = schedule.server_zone().key if row.cron else None
        if row.last_cron_fired_at is not None:
            # A new time counts from now on: its earlier occurrences were not missed.
            row.last_cron_fired_at = datetime.now(UTC)
    if enabled is not None:
        row.enabled = enabled
    row.updated_at = datetime.now(UTC)
    await session.commit()

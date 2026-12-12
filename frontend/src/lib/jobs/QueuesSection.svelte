<script lang="ts">
  import { fmtBytes, fmtDateTime, fmtDuration, fmtUtc, relTime } from "../format";
  import type { AgentReplicationActivity, FailedJob, RunningJob, ScanRunning } from "../api";
  import { help } from "../help";
  import { Alert, Badge, Button, DataTable, Field, Input } from "../ui";
  import ElapsedTime from "./ElapsedTime.svelte";
  import { FAILED_PAGE, jobsContext } from "./JobsController.svelte";

  // Jobs → Queues: disk and resource tiles, queue cards, the search index,
  // agent replication, running scans, running jobs and failed jobs. State and
  // actions live in the page's JobsController.
  const c = jobsContext.get();

  // FIX-11 — human GB for the low-space banner.
  function fmtGB(bytes: number): string {
    return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
  }

  // Friendly names for the disk watch roles. The backend labels rows by ROLE
  // ("tmp" = the app container's temp dir, which sits on the app's own disk);
  // spelled out here so "tmp" doesn't read as "only a scratch mount" when it is
  // in fact the free space of the filesystem the app itself runs on. Merged
  // rows arrive comma-joined ("tmp, postgres" = roles sharing one filesystem);
  // those use the SHORT names so a shared-disk row stays one readable line —
  // the parenthetical detail lives in the row tooltip's member list.
  const DISK_ROLE_NAMES: Record<string, string> = {
    thumbnails: "thumbnails",
    tmp: "temp (app disk)",
    postgres: "database (postgres)",
  };
  const DISK_ROLE_SHORT: Record<string, string> = {
    thumbnails: "thumbnails",
    tmp: "temp",
    postgres: "database",
  };
  function diskLabel(label: string): string {
    const parts = label.split(", ");
    if (parts.length > 1)
      return parts.map((p) => DISK_ROLE_SHORT[p] ?? p).join(" + ");
    return DISK_ROLE_NAMES[label] ?? label;
  }

  // Files/min for a running scan: seen ÷ elapsed since started_at. Deliberately
  // the same cumulative-average definition the SSE endpoint's `rate` uses, so
  // the Jobs page and the Admin live view never disagree. Evaluated against the
  // poll's clock (`c.clock`, the time the summary carrying `seen` arrived), so
  // it moves with each 4 s poll. Null when the backend sent no started_at or
  // under a second has passed (the divisor would explode).
  function scanFilesPerMin(s: ScanRunning): number | null {
    if (!s.started_at) return null;
    const started = Date.parse(s.started_at);
    if (Number.isNaN(started)) return null;
    const elapsedMin = (c.clock - started) / 60000;
    if (elapsedMin <= 1 / 60) return null;
    return (s.stats.seen ?? 0) / elapsedMin;
  }

  // Auto-scaled byte-rate ("12.4 MB/s").
  function fmtRate(bytesPerSec: number): string {
    return `${fmtBytes(bytesPerSec)}/s`;
  }

  // FIX-12 — the "attempts" column used to show procrastinate's raw per-job
  // counter. That number is honest but easily MISREAD: for extract it also counts
  // the staged-pipeline gate *reschedules* (a wait while a scan walks the same
  // library — no work done, never a failure), and legacy rows also carry pre-cap
  // stalled-job-reaper requeues. So a single file could read "attempted 137 times"
  // without ever having failed. We now pair attempts with the task's genuine-
  // failure retry budget (`retry_cap`) and split any excess out as reschedules/
  // requeues, so the number reads honestly (e.g. "2/2  +135 waiting").
  type AttemptsView = { main: string; extra: number; extraLabel: string; tooltip: string };
  function attemptsView(
    task: string,
    attempts: number | null,
    cap: number | null,
  ): AttemptsView {
    const a = attempts ?? 0;
    if (cap === null || cap === undefined) {
      // No retry configured (scan / periodic maintenance): a single failure is
      // terminal, so the raw count is already meaningful.
      return {
        main: String(a),
        extra: 0,
        extraLabel: "",
        tooltip: a === 0 ? "First run (no prior attempts)" : `${a} prior attempt${a === 1 ? "" : "s"}`,
      };
    }
    const tries = Math.min(a, cap);
    const extra = Math.max(0, a - cap);
    // Extract's excess are staged-pipeline reschedules (waits for a running scan);
    // any other task's excess (legacy pre-cap rows) are reaper requeues.
    const isExtract = task === "extract_item" || task.endsWith(".extract_item");
    const extraLabel = extra > 0 ? (isExtract ? `+${extra} waiting` : `+${extra} re-queued`) : "";
    const tooltip =
      extra > 0
        ? isExtract
          ? `${tries} of ${cap} genuine-failure retries used. The other ${extra} are staged-pipeline reschedules — the file was re-queued while a scan was running, not retried after a failure.`
          : `${tries} of ${cap} genuine-failure retries used. The other ${extra} are stalled-job-reaper re-queues (the worker died mid-job), not failures.`
        : `${tries} of ${cap} genuine-failure retries used (0 = first run).`;
    return { main: `${tries}/${cap}`, extra, extraLabel, tooltip };
  }


  function jobTarget(job: RunningJob): string {
    if (job.rel_path) return job.rel_path;
    const a = job.args ?? {};
    if (typeof a.rel_path === "string" && a.rel_path) return a.rel_path;
    if (typeof job.library_name === "string" && job.library_name) return `library: ${job.library_name}`;
    if (typeof a.library_id === "string") return `library ${a.library_id.slice(0, 8)}`;
    if (typeof a.item_id === "string") return `item ${a.item_id.slice(0, 8)}`;
    return "—";
  }

  function isThumbTask(task: string): boolean {
    return task === "thumb_item" || task.endsWith(".thumb_item");
  }

  // Job target with a trailing file-size suffix for THUMBNAIL tasks only (size
  // predicts thumbnail-generation duration — the user's rationale). Other tasks
  // render the bare target.
  function jobTargetDisplay(job: RunningJob): string {
    const base = jobTarget(job);
    if (isThumbTask(job.task) && typeof job.size === "number" && job.size > 0) {
      return `${base} (${fmtBytes(job.size)})`;
    }
    return base;
  }

  // Inline scan progress for a running scan_library job: match the job's
  // library_id + rel_path to a running ScanRun and surface its live stats.
  function scanProgressFor(
    job: RunningJob,
  ): ScanRunning | null {
    const summary = c.summary;
    if (job.task !== "scan_library" || !summary) return null;
    const a = job.args ?? {};
    const lid = typeof a.library_id === "string" ? a.library_id : null;
    if (!lid) return null;
    const rel = typeof a.rel_path === "string" ? a.rel_path : null;
    return (
      summary.scans_running.find(
        (r) => r.library_id === lid && (r.rel_path ?? null) === rel,
      ) ?? null
    );
  }

</script>
<!-- Agent replication cells -->
{#snippet replNameCell(a: AgentReplicationActivity)}<span class="font-medium">{a.name}</span>{/snippet}
{#snippet replSeqCell(a: AgentReplicationActivity)}<span class="tabular-nums text-muted">{a.seq_no.toLocaleString()}</span>{/snippet}
{#snippet replBatchCell(a: AgentReplicationActivity)}
  <span class="text-muted" title={fmtUtc(a.last_seen_at)}>{relTime(a.last_seen_at)}</span>
{/snippet}
{#snippet replReconcileCell(a: AgentReplicationActivity)}
  <span class="text-muted">{a.last_reconcile_at ? relTime(a.last_reconcile_at) : "never"}</span>
{/snippet}

<!-- Running-scan cells -->
{#snippet scanLibCell(s: ScanRunning)}<span class="font-medium">{s.library_name}</span>{/snippet}
{#snippet scanScopeCell(s: ScanRunning)}<span class="font-mono text-xs text-muted">{s.rel_path ?? "(whole library)"}</span>{/snippet}
{#snippet scanSeenCell(s: ScanRunning)}<span class="tabular-nums text-muted">{s.stats.seen ?? 0}</span>{/snippet}
{#snippet scanNewCell(s: ScanRunning)}<span class="tabular-nums text-muted">{s.stats.new ?? 0}</span>{/snippet}
{#snippet scanChangedCell(s: ScanRunning)}<span class="tabular-nums text-muted">{s.stats.changed ?? 0}</span>{/snippet}
{#snippet scanExcludedCell(s: ScanRunning)}<span class="tabular-nums text-muted">{s.stats.excluded ?? 0}</span>{/snippet}
{#snippet scanSizeCell(s: ScanRunning)}<span class="tabular-nums text-muted">{fmtBytes(s.stats.bytes_seen ?? 0)}</span>{/snippet}
{#snippet scanRateCell(s: ScanRunning)}
  {@const fpm = scanFilesPerMin(s)}
  <span class="tabular-nums text-muted">{fpm === null ? "—" : Math.round(fpm).toLocaleString()}</span>
{/snippet}

<!-- Running-job cells. The task cell carries the stalled chip (the row tint
     it replaced is not available in DataTable) and, for a scan, its live
     progress line. -->
{#snippet runTaskCell(job: RunningJob)}
  {@const prog = scanProgressFor(job)}
  <span class="flex flex-wrap items-center gap-1.5 font-mono text-xs">
    {job.task}
    {#if job.stalled}
      <span
        title={job.worker_id === null
          ? "No live worker owns this job (worker restarted) — the reaper will requeue it"
          : !job.worker_alive
            ? "This job's worker stopped sending heartbeats — the reaper will requeue it"
            : "Running far longer than expected — the reaper will requeue it"}><Badge tone="warn">stalled</Badge></span>
    {/if}
  </span>
  {#if prog}
    {@const pfpm = scanFilesPerMin(prog)}
    <span class="mt-0.5 block text-2xs text-muted">
      seen {prog.stats.seen ?? 0} · new {prog.stats.new ?? 0} · changed {prog.stats.changed ?? 0}{#if prog.stats.excluded} · excluded {prog.stats.excluded}{/if}
      {#if pfpm !== null}· {Math.round(pfpm).toLocaleString()}/min{/if}
      {#if prog.stats.bytes_seen}· {fmtBytes(prog.stats.bytes_seen)}{/if}
    </span>
  {/if}
{/snippet}
{#snippet runQueueCell(job: RunningJob)}<span class="text-muted">{job.queue}</span>{/snippet}
{#snippet runTargetCell(job: RunningJob)}
  <span class="block max-w-[28rem] truncate font-mono text-xs text-muted" title={jobTargetDisplay(job)}>{jobTargetDisplay(job)}</span>
{/snippet}
{#snippet attempts(task: string, n: number | null, cap: number | null)}
  {@const av = attemptsView(task, n, cap)}
  <span class="tabular-nums text-muted" title={av.tooltip}>
    {av.main}{#if av.extra > 0}<span class="ml-1 text-2xs font-normal">{av.extraLabel}</span>{/if}
  </span>
{/snippet}
{#snippet runAttemptsCell(job: RunningJob)}{@render attempts(job.task, job.attempts, job.retry_cap)}{/snippet}
{#snippet runForCell(job: RunningJob)}
  <!-- Live from the server-reported started_at; the static seconds_running
       snapshot when there is no parsable start. -->
  <span class="tabular-nums text-muted">
    {#if job.started_at && !Number.isNaN(Date.parse(job.started_at))}<ElapsedTime start={job.started_at} />{:else}{job.seconds_running === null ? "—" : fmtDuration(job.seconds_running)}{/if}
  </span>
{/snippet}

<!-- Failed-job cells -->
{#snippet failTaskCell(j: FailedJob)}<span class="font-mono text-xs">{j.task}</span>{/snippet}
{#snippet failQueueCell(j: FailedJob)}<span class="text-muted">{j.queue}</span>{/snippet}
{#snippet failAttemptsCell(j: FailedJob)}{@render attempts(j.task, j.attempts, j.retry_cap)}{/snippet}
{#snippet failAttemptedCell(j: FailedJob)}
  <span class="text-muted" title={j.attempted_at ? fmtUtc(j.attempted_at) : undefined}>{fmtDateTime(j.attempted_at)}</span>
{/snippet}
{#snippet failErrorCell(j: FailedJob)}
  {#if j.traceback}
    <!-- The traceback used to live in a hover title; a disclosure reaches
         touch and keyboard users too. -->
    <details class="max-w-[24rem]">
      <summary class="cursor-pointer truncate font-mono text-xs text-danger">{j.error ?? "—"}</summary>
      <pre class="mt-1 max-h-64 overflow-auto whitespace-pre-wrap rounded-control bg-surface-3 p-2 font-mono text-[11px]">{j.traceback}</pre>
    </details>
  {:else}
    <span class="block max-w-[24rem] truncate font-mono text-xs text-danger" title={j.error ?? undefined}>{j.error ?? "—"}</span>
  {/if}
{/snippet}

{#if c.summary}
  {@const summary = c.summary}
  <!-- FIX-11 low-space banner: danger at critical, warn at warn, hidden when ok.
       Data piggybacks the existing jobs-summary poll (summary.disk). -->
  {#if summary.disk && summary.disk.status !== "ok"}
    {@const crit = summary.disk.status === "critical"}
    <Alert tone={crit ? "danger" : "warn"} class="mt-3" title={crit ? "Critically low disk space" : "Low disk space"}>
      <p class="mt-0.5 text-xs">
        {#if crit}
          Thumbnail generation is paused (writes are refused) to protect the
          database. Free space, then reclaim via the daily/emergency thumbnail GC.
        {:else}
          Disk is running low — free space before it reaches the critical floor.
        {/if}
      </p>
      <ul class="mt-1 space-y-0.5 text-xs">
        {#each summary.disk.low as d (d.path)}
          <li>
            <span class="font-medium">{d.label}</span>
            <span class="text-current/70">({d.path})</span>:
            {fmtGB(d.free)} free of {fmtGB(d.total)}
            ({d.pct_free.toFixed(1)}%) — {d.reason}
          </li>
        {/each}
      </ul>
      {#if summary.disk.alerting && (!summary.disk.alerting.enabled || summary.disk.alerting.channels === 0)}
        <p class="mt-1.5 text-xs font-medium"
          title="The disk monitor records hourly-deduped warn/critical/recovery events, but delivery needs the 'System: low disk space' rule ENABLED with at least one channel (webhook/SMTP) attached — it ships disabled so nothing sends without your say-so. Set it up under the Alerts tab.">
          ⚠ No alert will be sent for this:
          {#if !summary.disk.alerting.enabled}the "System: low disk space" alert rule is disabled{:else}the rule has no channels attached{/if}
          — configure it in the Alerts tab.
        </p>
      {/if}
    </Alert>
  {/if}
  <!-- Resource monitors: always-on disk / CPU / I/O / network / DB tiles. All
       ride the existing jobs-summary poll (no new request). Each tile hides
       itself when its data is unavailable (no watched `paths`, a host
       with no load average / no /proc — non-Linux dev backend — or a failed DB
       probe). -->
  {#if (summary?.disk?.paths?.length ?? 0) > 0 || summary?.resources?.cpu?.percent != null || summary?.resources?.io || summary?.resources?.net || summary?.resources?.db}
    <!-- auto-fit: every resource card shares ONE row when the viewport is wide
         enough (min 240px per card) and reflows to fewer columns as it narrows —
         no breakpoint tuning, the DB card no longer wraps alone on wide screens. -->
    <div class="mt-4 grid gap-3 grid-cols-[repeat(auto-fit,minmax(240px,1fr))]">
      {#if summary?.disk?.paths && summary.disk.paths.length > 0}
        <div class="rounded-xl border border-slate-200 p-3 dark:border-slate-800">
          <div class="flex items-center justify-between gap-2">
            <span class="font-medium">Disk space</span>
            <span
              class="text-xs text-slate-600 dark:text-slate-400"
              title="Free headroom on each filesystem the app monitors: the thumbnail cache, the app container's temp dir (i.e. the disk the app itself runs on), and — when the pgdata volume is mounted (compose default) — the filesystem holding the Postgres database. Roles on the same filesystem merge into one row. Rows turn amber/red as they approach the low-space floors that pause thumbnail writes.">
              monitored paths
            </span>
          </div>
          <div class="mt-2 space-y-2">
            {#each summary.disk.paths as d (d.path)}
              {@const used = Math.max(0, d.total - d.free)}
              {@const usedPct = d.total > 0 ? Math.min(100, (used / d.total) * 100) : 0}
              {@const warn = d.status === "warn"}
              {@const crit = d.status === "critical"}
              <div
                class="rounded-lg px-2 py-1 {crit ? 'bg-danger-bg' : warn ? 'bg-warn-bg' : ''}">
                <div class="flex items-baseline justify-between gap-2 text-xs">
                  <span
                    class="truncate font-medium"
                    title={d.members && d.members.length > 1
                      ? d.members.map((m) => `${diskLabel(m.label)}: ${m.path}`).join("\n")
                      : d.path}>{diskLabel(d.label)}</span>
                  <span
                    class="tabular-nums text-slate-500"
                    title="{fmtBytes(used)} used of {fmtBytes(d.total)} — {fmtBytes(d.free)} ({d.pct_free.toFixed(0)}%) free">
                    {fmtBytes(d.free)} free · {usedPct.toFixed(0)}% used
                  </span>
                </div>
                <div
                  class="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-surface-3"
                  title="{fmtBytes(used)} used of {fmtBytes(d.total)}">
                  <div
                    class="h-full rounded-full {crit ? 'bg-danger' : warn ? 'bg-warn' : 'bg-ok'}"
                    style="width: {usedPct}%"></div>
                </div>
              </div>
            {/each}
          </div>
        </div>
      {/if}

      {#if summary?.resources?.cpu?.percent != null}
        {@const cpu = summary.resources.cpu}
        {@const pct = cpu.percent ?? 0}
        {@const barPct = Math.min(100, Math.max(0, pct))}
        {@const hot = pct >= 95}
        {@const warm = pct >= 80}
        <div class="rounded-xl border border-slate-200 p-3 dark:border-slate-800">
          <div class="flex items-center justify-between gap-2">
            <span class="font-medium">CPU</span>
            <span
              class="tabular-nums text-xs text-slate-500"
              title="Utilization sampled across ALL cores between polls (busy time / total time from /proc/stat) — 100% means every core fully busy.">
              {pct}%
            </span>
          </div>
          <div class="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-surface-3">
            <div
              class="h-full rounded-full {hot ? 'bg-danger' : warm ? 'bg-warn' : 'bg-ok'}"
              style="width: {barPct}%"></div>
          </div>
          <div
            class="mt-1.5 tabular-nums text-xs text-slate-500"
            title="Unix run-queue load averages over 1 / 5 / 15 minutes (saturation: can exceed the core count when work is queued waiting for CPU) and the core count.">
            load {cpu.load1?.toFixed(2) ?? "—"} / {cpu.load5?.toFixed(2) ?? "—"} / {cpu.load15?.toFixed(2) ?? "—"}
            {#if cpu.cores != null}· {cpu.cores} core{cpu.cores === 1 ? "" : "s"}{/if}
          </div>
        </div>
      {/if}

      <!-- Combined I/O + network tile: each side alone left too much horizontal
           whitespace (two short rows per card), so disk throughput and network
           throughput share one card as side-by-side columns. B/s computed
           client-side between polls from the cumulative /proc counters; "—" on
           the first poll; a side hides itself when its counters are absent. -->
      {#if summary?.resources?.io || summary?.resources?.net}
        <div class="rounded-xl border border-slate-200 p-3 dark:border-slate-800">
          <div class="flex items-center justify-between gap-2">
            <span class="font-medium">I/O &amp; network</span>
            <span
              class="text-xs text-slate-600 dark:text-slate-400"
              title="Left: whole-disk read/write throughput across physical block devices (cumulative /proc/diskstats deltas between polls; partitions and loop/dm excluded). Right: receive/transmit summed across all interfaces except loopback (/proc/net/dev deltas).">
              throughput
            </span>
          </div>
          <div class="mt-2 grid grid-cols-2 gap-3">
            {#if summary?.resources?.io}
              <div>
                <div class="text-xs text-slate-600 dark:text-slate-400">disk</div>
                {#if c.ioRate}
                  <div class="tabular-nums text-sm text-slate-600 dark:text-slate-300">
                    {fmtRate(c.ioRate.read)} <span class="text-xs text-slate-600 dark:text-slate-400">read</span>
                  </div>
                  <div class="mt-0.5 tabular-nums text-sm text-slate-600 dark:text-slate-300">
                    {fmtRate(c.ioRate.write)} <span class="text-xs text-slate-600 dark:text-slate-400">write</span>
                  </div>
                {:else}
                  <div class="text-sm text-slate-600 dark:text-slate-400">—</div>
                {/if}
              </div>
            {/if}
            {#if summary?.resources?.net}
              <div>
                <div class="text-xs text-slate-600 dark:text-slate-400">network</div>
                {#if c.netRate}
                  <div class="tabular-nums text-sm text-slate-600 dark:text-slate-300">
                    {fmtRate(c.netRate.rx)} <span class="text-xs text-slate-600 dark:text-slate-400">rx</span>
                  </div>
                  <div class="mt-0.5 tabular-nums text-sm text-slate-600 dark:text-slate-300">
                    {fmtRate(c.netRate.tx)} <span class="text-xs text-slate-600 dark:text-slate-400">tx</span>
                  </div>
                {:else}
                  <div class="text-sm text-slate-600 dark:text-slate-400">—</div>
                {/if}
              </div>
            {/if}
          </div>
        </div>
      {/if}

      <!-- Postgres health tile. Amber highlights are INFORMATIONAL thresholds
           (documented in the tooltip), not alerts. -->
      {#if summary?.resources?.db}
        {@const db = summary.resources.db}
        {@const idleHot = db.longest_idle_in_tx_s > 60}
        {@const queryHot = db.longest_query_s > 300}
        {@const cacheHot = db.cache_hit_ratio != null && db.cache_hit_ratio < 0.9}
        <div class="rounded-xl border border-slate-200 p-3 dark:border-slate-800">
          <div class="flex items-center justify-between gap-2">
            <span class="font-medium">Database</span>
            <span class="tabular-nums text-xs text-slate-500">
              {#if db.db_size_bytes}
                <span title="Whole-database size on disk (pg_database_size): every table, index, and TOAST segment. Grows with the catalog — a steadily growing value is normal; plan disk headroom from it.">{fmtBytes(db.db_size_bytes)}</span>
                ·
              {/if}
              <span title="Live backends from pg_stat_activity for this database (active / idle-in-transaction breakdown).">{db.backends} conn</span>
            </span>
          </div>
          <div class="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs">
            <span class="text-slate-500">active <b class="tabular-nums text-slate-700 dark:text-slate-200">{db.active}</b></span>
            <span class="{idleHot ? 'text-amber-600 dark:text-amber-400' : 'text-slate-500'}"
              title="Backends idle inside an open transaction, and the age of the longest such session. Amber above 60s (informational — a long idle-in-transaction can hold locks / bloat).">
              idle-in-tx <b class="tabular-nums">{db.idle_in_tx}</b>
              {#if db.longest_idle_in_tx_s > 0}<span class="text-slate-600 dark:text-slate-400">({fmtDuration(db.longest_idle_in_tx_s)})</span>{/if}
            </span>
            {#if db.waiting > 0}
              <span class="text-slate-500">waiting <b class="tabular-nums">{db.waiting}</b></span>
            {/if}
          </div>
          <div class="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs">
            <span class="{queryHot ? 'text-amber-600 dark:text-amber-400' : 'text-slate-500'}"
              title="Age of the longest currently-running query. Amber above 5m (informational).">
              longest query <b class="tabular-nums">{db.longest_query_s > 0 ? fmtDuration(db.longest_query_s) : "—"}</b>
            </span>
            <span class="{cacheHot ? 'text-amber-600 dark:text-amber-400' : 'text-slate-500'}"
              title="Shared-buffer cache hit ratio (blks_hit / (hit + read)). Amber below 90% (informational — a cold cache or an undersized shared_buffers).">
              cache {db.cache_hit_ratio != null ? `${(db.cache_hit_ratio * 100).toFixed(1)}%` : "—"}
            </span>
          </div>
          <div class="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs text-slate-500">
            <span>deadlocks <b class="tabular-nums {db.deadlocks > 0 ? 'text-amber-600 dark:text-amber-400' : ''}">{db.deadlocks}</b></span>
            <span title="Temporary files spilled to disk since the stats were last reset (a sign of work_mem pressure).">temp files <b class="tabular-nums">{db.temp_files}</b></span>
            <span title="Total procrastinate 'todo' backlog across all queues.">queue backlog <b class="tabular-nums">{db.queue_backlog}</b></span>
          </div>
          {#if db.largest_tables?.length}
            <div class="mt-1 text-xs text-slate-500"
              title="Largest tables by TOTAL on-disk size (table + its indexes + TOAST). 'items' dominating is normal — it IS the catalog; a runaway procrastinate/app_logs/doc_chunks table here is the early signal of a retention problem.">
              largest:
              {#each db.largest_tables as t, i (t.name)}
                {i > 0 ? ", " : ""}<span class="whitespace-nowrap">{t.name} <b class="tabular-nums">{fmtBytes(t.bytes)}</b></span>
              {/each}
            </div>
          {/if}
        </div>
      {/if}
    </div>
  {/if}
  <!-- Queue summary cards -->
  <div class="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
    {#each c.displayQueues as q (q)}
      {@const failed = c.qCount(q, "failed")}
      {@const stalled = c.qStalled(q)}
      <div class="rounded-xl border border-slate-200 p-3 dark:border-slate-800">
        <div class="flex items-center justify-between gap-2">
          <span class="font-medium capitalize">{q}</span>
          <span class="flex items-center gap-1">
            {#if stalled > 0}
              <span title="stalled doing jobs the reaper will act on"><Badge tone="warn">{stalled} stalled</Badge></span>
            {/if}
            {#if failed > 0}
              <Badge tone="danger">{failed} failed</Badge>
            {/if}
          </span>
        </div>
        {#if q === "extract"}
          <!-- Backlog depth is the headline signal for the extract queue. -->
          <div class="mt-2 flex items-baseline gap-2">
            <span class="text-3xl font-bold tabular-nums text-accent-text">
              {summary?.extract.depth ?? 0}
            </span>
            <span class="text-xs text-slate-500">queued</span>
          </div>
          <div class="mt-1 text-xs text-slate-500">
            ETA {c.queueEta("extract", summary?.extract.depth ?? 0)}
            {#if c.rates["extract"] != null && c.rates["extract"] > 0}
              <span class="text-slate-600 dark:text-slate-400">· {c.rates["extract"].toFixed(1)}/s</span>
            {/if}
          </div>
          {#if summary?.staged_pipeline && summary.scans_running.length > 0}
            <!-- UI-T14: staged mode holds extraction until the running scan ends -->
            <div class="mt-1 text-xs font-medium text-amber-600 dark:text-amber-400"
              title="Staged pipeline is on: extraction is deferred until the running scan finishes walking, so the scan and extract workers don't hit disk/network at once.">
              staged — waiting for scan
            </div>
          {/if}
        {/if}
        {#if q === "thumbs" && summary?.thumbs}
          <!-- Thumbnail-creation monitor: pending headline + whole-cache totals. -->
          <div class="mt-2 flex items-baseline gap-2">
            <span class="text-3xl font-bold tabular-nums text-accent-text">
              {c.qCount(q, "todo")}
            </span>
            <span class="text-xs text-slate-500">pending</span>
          </div>
          <div class="mt-1 text-xs text-slate-500"
            title="Average completion rate of the thumbnail queue over the last few polls and the resulting ETA to clear the current backlog. '—' until at least two samples are seen.">
            {#if c.ratePerMin("thumbs") != null}
              ~{Math.round(c.ratePerMin("thumbs") ?? 0)}/min · ETA {c.queueEta("thumbs", c.qCount(q, "todo"))}
            {:else}
              —
            {/if}
          </div>
          <div class="mt-1 text-xs text-slate-500"
            title="Thumbnails generated into the cache (rows in the thumbnail manifest) and the total bytes they occupy on disk. Failed generations show as the queue's failed count.">
            generated <b class="tabular-nums text-slate-700 dark:text-slate-200">{summary.thumbs.generated}</b>
            · {fmtBytes(summary.thumbs.bytes)}
          </div>
          {#if summary.thumbs.budget_bytes}
            {@const budgetPct = (summary.thumbs.bytes / summary.thumbs.budget_bytes) * 100}
            {@const overB = summary.thumbs.over_budget}
            <div class="mt-1 text-xs {overB ? 'text-amber-600 dark:text-amber-400' : 'text-slate-500'}"
              title="How full the ADVISORY thumbnail storage budget is (cache size ÷ budget). Passing 100% stops nothing and deletes nothing — the disk-space floors drive emergency eviction independently; to shrink the cache itself, run 'Thumbnail cache GC' in Scheduled maintenance below or disable thumbnailing for libraries that don't need it (anything removed regenerates on demand). Change the budget with FILEARR_THUMBNAIL_BUDGET_GB (0 disables): on a Proxmox deploy add e.g. FILEARR_THUMBNAIL_BUDGET_GB=50 to ~/.config/filearr/env.overrides on the host (applied every deploy), or edit /opt/filearr/.env in the CT and run 'docker compose up -d'. On Docker/Unraid set the variable on the app and worker containers.">
              budget <b class="tabular-nums">{budgetPct.toFixed(0)}%</b> of {fmtBytes(summary.thumbs.budget_bytes)}{overB ? " — over" : ""}
            </div>
            <div class="mt-1 h-1.5 w-full overflow-hidden rounded-full bg-surface-3">
              <div
                class="h-full rounded-full {budgetPct > 100 ? 'bg-danger' : budgetPct > 80 ? 'bg-warn' : 'bg-ok'}"
                style="width: {Math.min(100, budgetPct)}%"></div>
            </div>
          {/if}
        {/if}
        {#if q === "scan" && summary?.scan_throughput}
          <!-- Aggregate walk throughput across recent FINISHED scans. Weighted
               (total files ÷ total walk seconds), so one tiny scoped rescan
               cannot skew it the way averaging per-run rates would. -->
          {@const tp = summary.scan_throughput}
          <div class="mt-2 flex items-baseline gap-2">
            <span class="text-3xl font-bold tabular-nums text-accent-text">
              {tp.runs > 0 ? Math.round(tp.files_per_min).toLocaleString() : "—"}
            </span>
            <span class="text-xs text-slate-500">files/min avg</span>
          </div>
          <div class="mt-1 text-xs text-slate-500"
            title="Weighted average across finished scans in the window: total files walked ÷ total walk seconds. NOT the mean of each run's rate — that would let a 3-file rescan outweigh a 500k-file full scan. Only the directory walk counts; extraction runs out-of-band on the extract queue.">
            {#if tp.runs > 0}
              {tp.runs} run{tp.runs === 1 ? "" : "s"} · last {tp.window_days}d
            {:else}
              no finished scans in the last {tp.window_days}d
            {/if}
          </div>
          {#if tp.runs > 0}
            <div class="mt-1 text-xs text-slate-500"
              title="Total files walked and their total on-disk size across those runs, with the resulting throughput.">
              walked <b class="tabular-nums text-slate-700 dark:text-slate-200">{tp.files.toLocaleString()}</b>
              · {fmtBytes(tp.bytes)}{#if tp.bytes_per_s > 0} · {fmtRate(tp.bytes_per_s)}{/if}
            </div>
          {/if}
        {/if}
        <div class="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs">
          <span class="text-slate-500">todo <b class="tabular-nums text-slate-700 dark:text-slate-200">{c.qCount(q, "todo")}</b></span>
          <span class="text-slate-500">doing <b class="tabular-nums text-slate-700 dark:text-slate-200">{c.qCount(q, "doing")}</b></span>
          {#if stalled > 0}
            <span class="text-amber-600 dark:text-amber-400">stalled <b class="tabular-nums">{stalled}</b></span>
          {/if}
          <span class="text-slate-500">done <b class="tabular-nums text-slate-700 dark:text-slate-200">{c.qCount(q, "succeeded")}</b></span>
          <span class={failed > 0 ? "text-danger" : "text-muted"}>failed <b class="tabular-nums">{failed}</b></span>
        </div>

        <!-- UI-T14: per-queue priority stepper (admin). Shows the current default
             and applies a new priority to this queue's PENDING (todo) jobs;
             running jobs keep the priority they were fetched with. -->
        {#if c.canOperate}
          <div class="mt-3 border-t border-border pt-2">
            <div class="flex items-start gap-2">
              <Field
                label="priority"
                hint="new jobs: {c.prioDefault(q)} (config); apply re-prioritises pending jobs only"
                error={c.prioFieldErr[q] || undefined}>
                <div class="flex items-center gap-1">
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label="Lower {q} priority"
                    title="lower priority (runs later)"
                    onclick={() => c.prioStep(q, -1)}
                    disabled={c.prioBusy[q]}>−</Button>
                  <div class="w-16">
                    <Input
                      size="sm"
                      class="text-center tabular-nums"
                      inputmode="numeric"
                      value={c.prioText(q)}
                      oninput={(e) => {
                        c.prioInput[q] = (e.currentTarget as HTMLInputElement).value;
                        c.prioFieldErr[q] = "";
                      }}
                      onblur={() => c.prioParse(q)}
                      disabled={c.prioBusy[q]} />
                  </div>
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label="Raise {q} priority"
                    title="higher priority (runs sooner)"
                    onclick={() => c.prioStep(q, 1)}
                    disabled={c.prioBusy[q]}>+</Button>
                </div>
              </Field>
              <Button
                size="sm"
                class="ml-auto mt-4"
                onclick={() => c.applyPriority(q)}
                disabled={c.prioBusy[q]}
                title="Apply this priority to the queue's pending (todo) jobs — running jobs are unaffected.">
                {c.prioBusy[q] ? "…" : `apply to ${c.qCount(q, "todo")}`}</Button>
            </div>
            {#if c.prioMsg[q]}<div class="mt-1 text-2xs text-muted">{c.prioMsg[q]}</div>{/if}
            {#if c.prioErr[q]}
              <Alert tone="danger" class="mt-1" onDismiss={() => (c.prioErr[q] = "")}>{c.prioErr[q]}</Alert>
            {/if}
          </div>
        {:else}
          <div class="mt-3 border-t border-border pt-2 text-2xs text-muted">
            priority for new jobs: <span class="tabular-nums">{c.prioDefault(q)}</span>
          </div>
        {/if}

        <!-- Upcoming scheduled work for this queue (≤3 soonest). Rides the same
             poll (summary.upcoming). Omitted entirely when the queue has none. -->
        {#if summary?.upcoming?.[q]?.length}
          <div class="mt-3 border-t border-slate-100 pt-2 dark:border-slate-800">
            <div class="text-[10px] font-medium uppercase tracking-wide text-slate-600 dark:text-slate-400">Upcoming</div>
            <ul class="mt-1 space-y-0.5">
              {#each summary.upcoming[q] as u (u.label + u.at)}
                <li
                  class="flex items-baseline justify-between gap-2 text-[11px] text-slate-500"
                  title="{u.task} — {u.label} at {fmtDateTime(u.at)} ({fmtUtc(u.at)})">
                  <span class="truncate">{u.label}</span>
                  <span class="shrink-0 tabular-nums text-slate-600 dark:text-slate-400">{relTime(u.at, c.clock)}</span>
                </li>
              {/each}
            </ul>
          </div>
        {/if}
      </div>
    {/each}
  </div>
  <p class="mt-2 text-xs text-slate-500">{help("job_priority")}</p>
  <!-- Meili sync strip -->
  {#if summary.meili}
    {@const m = summary.meili}
    <div class="mt-4 flex flex-wrap items-center gap-3 rounded-xl border border-border px-4 py-2 text-sm">
      <span class="font-medium">Search index</span>
      {#if !m.healthy}
        <Badge tone="danger">unreachable</Badge>
      {:else if m.in_sync}
        <Badge tone="ok">in sync</Badge>
      {:else}
        <Badge tone="warn">drift {m.drift ?? "?"}</Badge>
      {/if}
      <span class="text-muted">docs <b class="tabular-nums text-fg">{m.document_count ?? "—"}</b></span>
      <span class="text-muted">postgres active <b class="tabular-nums text-fg">{m.postgres_active}</b></span>
      {#if m.is_indexing}
        <span class="flex items-center gap-1 text-xs text-muted">
          <span class="inline-block h-3 w-3 animate-spin rounded-full border-2 border-border-strong border-t-accent" aria-hidden="true"></span>
          indexing
        </span>
      {/if}
      {#if m.failed_tasks}
        <span title="Meilisearch tasks that failed for this index in the last 24 hours (document writes are fire-and-forget; this is the only place they surface)">
          <Badge tone="danger">{m.failed_tasks.toLocaleString()} failed Meili task{m.failed_tasks === 1 ? "" : "s"} (24h)</Badge>
        </span>
      {:else if m.failed_tasks_total}
        <span title="No Meilisearch task failed in the last 24 hours; this is old history Meili still keeps. Maintenance → 'Clear failed search-index tasks' removes the records (the index itself is untouched).">
          <Badge>{m.failed_tasks_total.toLocaleString()} old failed Meili task{m.failed_tasks_total === 1 ? "" : "s"} (history)</Badge>
        </span>
      {/if}
      {#if m.last_failed_task && m.failed_tasks}
        <div class="basis-full text-xs text-danger">
          <span class="font-medium">Latest Meili failure</span>
          ({m.last_failed_task.type ?? "task"}{m.last_failed_task.finished_at ? `, ${fmtDateTime(m.last_failed_task.finished_at)}` : ""}):
          <code class="break-all">{m.last_failed_task.code ?? ""}</code>
          {m.last_failed_task.message}
        </div>
      {/if}
    </div>
  {/if}

  <!-- Agent replication (not queue jobs: independent per-agent apply lanes) -->
  {#if summary.agent_replication?.length > 0}
    <h3 class="mt-6 text-base font-semibold">Agent replication</h3>
    <p class="mt-1 text-xs text-muted">
      Inventory streaming in from remote agents. Replication is not a queue
      job — each agent applies its own seq-ordered batches through the API,
      independently and without blocking other agents or the worker queues —
      so it appears here rather than under running jobs. Applied seq is the
      agent's contiguous replication watermark — the highest change sequence
      central has durably applied.
    </p>
    <DataTable
      class="mt-2"
      caption="Agent replication"
      captionHidden
      columns={[
        { key: "name", label: "Agent", cell: replNameCell },
        { key: "seq_no", label: "Applied seq", align: "right", cell: replSeqCell },
        { key: "last_seen_at", label: "Last batch", cell: replBatchCell },
        { key: "last_reconcile_at", label: "Last reconcile", cell: replReconcileCell },
      ]}
      rows={summary.agent_replication}
      rowKey={(a) => a.id}
    />
  {/if}

  <!-- Running scans -->
  {#if summary.scans_running.length > 0}
    <h3 class="mt-6 text-base font-semibold">Running scans</h3>
    <DataTable
      class="mt-2"
      caption="Running scans"
      captionHidden
      columns={[
        { key: "library_name", label: "Library", cell: scanLibCell },
        { key: "rel_path", label: "Scope", cell: scanScopeCell },
        { key: "seen", label: "Seen", cell: scanSeenCell },
        { key: "new", label: "New", cell: scanNewCell },
        { key: "changed", label: "Changed", cell: scanChangedCell },
        { key: "excluded", label: "Excluded", align: "right", cell: scanExcludedCell },
        { key: "bytes_seen", label: "Size", align: "right", cell: scanSizeCell },
        { key: "files_per_min", label: "Files/min", align: "right", cell: scanRateCell },
      ]}
      rows={summary.scans_running}
      rowKey={(s) => s.id}
    />
    <p class="mt-2 text-xs text-muted">
      Excluded counts files the library's category/group selection or the
      exclusion presets rejected (seen + excluded = files enumerated). Size is
      the total on-disk size walked so far. Files/min is the average since the
      scan started (seen ÷ elapsed), not an instantaneous rate; seen advances in
      batches of 250, so short scans read as a staircase.
    </p>
  {/if}

  <!-- Running now -->
  <h3 class="mt-6 text-base font-semibold">Running now</h3>
  <DataTable
    class="mt-2"
    caption="Running jobs"
    captionHidden
    stackBelow="lg"
    columns={[
      { key: "task", label: "Task", cell: runTaskCell },
      { key: "queue", label: "Queue", cell: runQueueCell },
      { key: "target", label: "Target", cell: runTargetCell },
      { key: "attempts", label: "Attempts", align: "right", cell: runAttemptsCell },
      { key: "running_for", label: "Running for", align: "right", cell: runForCell },
    ]}
    rows={summary.running}
    rowKey={(j) => j.id}
    emptyMessage="No jobs are executing right now. Queued work shows here as soon as a worker picks it up."
  />
  {#if summary.running.length > 0}
    <p class="mt-2 text-xs text-muted">
      Attempts shows tries used against each task's genuine-failure retry budget
      (attempts/cap). Extract re-queues itself while a scan is running — those waits
      are counted separately as “waiting”, not as failed tries, so a file is never
      retried past its cap after a real failure.
    </p>
  {/if}

  <!-- Failed jobs (FIX-8: paginated + clearable) -->
  <div class="mt-6 flex items-center gap-3">
    <h3 class="text-base font-semibold">Failed jobs</h3>
    {#if c.failuresTotal > 0}
      <span class="text-xs text-muted">{c.failuresTotal} total</span>
    {/if}
    <div class="grow"></div>
    {#if c.canOperate && c.failuresTotal > 0}
      <Button
        size="sm"
        variant="danger"
        onclick={() => c.clearFailed()}
        disabled={c.clearingFailed}
        title="Delete every failed job history row now. Does not affect queued or running work; failed rows also age out automatically on retention.">
        {c.clearingFailed ? "Clearing…" : "Clear failed history"}</Button>
    {/if}
  </div>
  {#if c.clearFailedError}
    <Alert tone="danger" class="mt-2" onDismiss={() => (c.clearFailedError = "")}>{c.clearFailedError}</Alert>
  {/if}
  <DataTable
    class="mt-2"
    caption="Failed jobs"
    captionHidden
    stackBelow="lg"
    columns={[
      { key: "task", label: "Task", cell: failTaskCell },
      { key: "queue", label: "Queue", cell: failQueueCell },
      { key: "attempts", label: "Attempts", cell: failAttemptsCell },
      { key: "attempted_at", label: "Last attempt", cell: failAttemptedCell },
      { key: "error", label: "Error", cell: failErrorCell },
    ]}
    rows={c.failures}
    rowKey={(j) => j.id}
    emptyMessage="No failed jobs. A job that exhausts its retries shows here with its error."
  />
  {#if c.failures.length > 0}
    <div class="mt-2 flex flex-wrap items-center gap-3 text-xs text-muted">
      <span>
        {c.failuresOffset + 1}–{Math.min(c.failuresOffset + FAILED_PAGE, c.failuresTotal)} of {c.failuresTotal}
      </span>
      <Button size="sm" onclick={() => c.failuresPage(-1)} disabled={c.failuresOffset === 0}>Prev</Button>
      <Button
        size="sm"
        onclick={() => c.failuresPage(1)}
        disabled={c.failuresOffset + FAILED_PAGE >= c.failuresTotal}>Next</Button>
    </div>
    {#if c.failuresError}
      <Alert tone="danger" class="mt-2" onDismiss={() => (c.failuresError = "")}>{c.failuresError}</Alert>
    {/if}
    <p class="mt-2 text-xs text-muted">
      Attempts counts tries used against the task's genuine-failure retry budget
      (attempts/cap); a large legacy number can include reschedules/requeues, not
      repeated failures. Error is the sanitized failure message recorded per
      attempt; expand it for the traceback. Pre-middleware failures show — (worker
      logs only).
    </p>
  {/if}
{/if}
<p class="mt-2 text-xs text-muted">{help("job_history_retention")}</p>

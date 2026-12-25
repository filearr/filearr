// The Jobs page's one state owner (P9 ruling 5). JobsPage.svelte (the shell)
// creates it once and provides it through context; the section components
// (Queues / Maintenance / Backups / System) only render it and call its
// actions. It owns the refresh gate, the poller, the latest() failures loader,
// the throughput samples and the backup-tracking timer; `destroy()` stops all
// of them when the shell goes away.
//
// UI-T10 — live job-system dashboard. Polls ONE composite endpoint
// (`/system/jobs/summary`) every 4s while any job runs or is queued, else
// every 15s (P10 ruling 13, jobsPollInterval), ONLY while this tab is actually
// visible (document.visibilityState) so a backgrounded tab never hammers the
// API; a failing summary backs the poll off (polling.ts). The poll adds only the parts the visible sub renders (jobsParts.ts); a
// forced refresh after an action loads every part.

import { getContext, setContext } from "svelte";
import { pollResult, usePolling, type Poller } from "../polling";
import { assessBackup, startTrack, type BackupFetch, type BackupTrack } from "../backupTrack";
import { latest } from "../latest";
import { refreshGate, type RefreshOpts } from "../refreshGate";
import { pushSample, queueEta as etaFor, rateOf, type RateSample } from "../jobsRate";
import { intOrNull } from "../numInput";
import { cronProblem } from "../scheduleNext";
import { canSeePanel, type PanelKey } from "../access";
import {
  JOBS_BUSY_POLL_MS,
  jobsPollInterval,
  partsForSub,
  refreshParts,
  type JobsPart,
  type RefreshKind,
} from "../jobsParts";
import { focusPanel, focusRowButton } from "../rowPanel";
import { confirm, promptText } from "../ui";
import type { JobsSub } from "../routes";
import {
  clearFailedJobs,
  downloadBackup,
  failedJobs,
  jobsSummary,
  listBackups,
  listMaintenance,
  reapStalledJobs,
  runBackup,
  runMaintenance,
  setJobPriority,
  setMaintenanceMode,
  updateMaintenance,
  type AuthPrincipal,
  type BackupBundle,
  type FailedJob,
  type JobsSummary,
  type MaintenanceTask,
  type ReapResult,
  errorMessage,
  errorStatus,
} from "../api";

/** The busy poll period (the idle one is longer: jobsPollInterval). */
export const POLL_MS = JOBS_BUSY_POLL_MS;
// Fixed display order for the queue cards (matches the worker's queue names).
// `thumbs` sits after `index` (the thumbnail-creation monitor). Any OTHER queue
// the backend reports (embed / alerts / exports / a future queue) is appended
// dynamically by `displayQueues` so no queue silently disappears from the page.
const QUEUES = ["scan", "extract", "index", "thumbs", "maintenance"] as const;

// FIX-8 — paginated failed-jobs list + manual clear. The failures table used
// to render the fixed 10 rows the summary embeds (`failed_recent`); it now
// pages the real `/system/failed-jobs` endpoint so it can never grow unbounded
// on screen and an operator can clear the accumulated history.
export const FAILED_PAGE = 25;

// UI-T14 — per-queue priority stepper range.
export const PRIO_MIN = -100;
export const PRIO_MAX = 100;

// Maintenance panel — the registry of periodic housekeeping tasks with
// schedule overrides + run-now (rides refresh() on a slower 30s throttle:
// schedules change rarely and the list is a heavier join than the summary).
const MAINT_POLL_MS = 30_000;

// A backup job is queued or running: poll its outcome every 3 s.
const BACKUP_POLL_MS = 3000;

// Rolling throughput samples per counter KEY (jobsRate.ts). Each poll appends
// {t, done}; the rate is the delta across the window, "—" (null) until there
// are 2 samples. A falling counter (the daily history purge) or a gap longer
// than a few polls (hidden tab) restarts the window (B47). Used for the
// extract backlog and the thumbs queue's completed count.
const RATE_OPTS = { window: 6, maxGapMs: POLL_MS * 3 };

// Procrastinate's raw states for a run that is waiting or executing: the
// task's queueing lock refuses another run while either holds.
export function inProgress(t: MaintenanceTask | undefined): boolean {
  const st = t?.last_run?.status;
  return st === "todo" || st === "doing";
}

/** The tracked backup job failed. BackupsSection renders this message with
 *  "Queues" linked to the sub that holds Failed jobs. */
export const BACKUP_JOB_FAILED = "The backup job failed; its error is in Failed jobs on the Queues tab.";

export type JobsAccess = { me: AuthPrincipal | null; authDisabled: boolean };

export type JobsControllerInit = {
  /** The shell's props, read live (they are reactive). */
  access: () => JobsAccess;
  sub: () => JobsSub | null;
  /** `$props.id()` of the shell: prefixes the cron editor ids. */
  uid: string;
};

export class JobsController {
  readonly #access: () => JobsAccess;
  readonly #sub: () => JobsSub | null;
  readonly #uid: string;

  constructor(init: JobsControllerInit) {
    this.#access = init.access;
    this.#sub = init.sub;
    this.#uid = init.uid;
  }

  /** May the current principal see `panel`? (access.ts) */
  see(panel: PanelKey): boolean {
    const a = this.#access();
    return canSeePanel(panel, a.me, a.authDisabled);
  }

  // Every backup route is admin-only, so the card is not drawn and nothing is
  // fetched for other roles (F2: no request that can only 403).
  get showBackups(): boolean {
    return this.see("backups");
  }

  // Admin-only operator controls (run now, schedule edit, priority, reap,
  // clear failed, maintenance mode): hidden for other roles (review focus 2).
  get canOperate(): boolean {
    return this.see("jobControls");
  }

  // --- summary ------------------------------------------------------------
  summary = $state<JobsSummary | null>(null);

  // Union of the fixed order + any extra queue present in the summary (alphabetical),
  // so embed/alerts/exports and future queues always render a card.
  displayQueues = $derived.by<string[]>(() => {
    const fixed = QUEUES as readonly string[];
    const present = this.summary?.queues ? Object.keys(this.summary.queues) : [];
    const extras = present.filter((q) => !fixed.includes(q)).sort();
    return [...fixed, ...extras];
  });
  error = $state("");
  loading = $state(false);
  lastUpdated = $state<number | null>(null);

  /** The poll-cadence clock for displays that are not elapsed-time text
   *  (relative "in N min" times, the scan files/min average): the moment the
   *  current summary arrived, so they move with each poll. Running-for and
   *  elapsed text tick every second in ElapsedTime instead. */
  get clock(): number {
    return this.lastUpdated ?? Date.now();
  }

  qCount(q: string, status: string): number {
    return this.summary?.queues?.[q]?.[status] ?? 0;
  }

  qStalled(q: string): number {
    return this.summary?.stalled?.by_queue?.[q] ?? 0;
  }

  // --- failed jobs ----------------------------------------------------------
  failures = $state<FailedJob[]>([]);
  failuresTotal = $state(0);
  failuresOffset = $state(0);
  clearingFailed = $state(false);
  // Action errors by origin, each rendered as an Alert under its control.
  clearFailedError = $state("");
  failuresError = $state("");

  // FIX-6 — stalled-job reaper controls. `reaping` guards the button; `reapMsg`
  // shows the last run's counts for a few seconds.
  reaping = $state(false);
  reapMsg = $state("");
  reapError = $state("");

  // --- priority stepper -----------------------------------------------------
  // UI-T14 — per-queue priority stepper. `prioInput` holds the raw text of the
  // pending edit per queue (absent = show the configured default), so typing
  // "-", clearing the box or entering a negative never snaps to 0 (B48); it is
  // parsed on blur and on apply, with a field error when it is not a whole
  // number in range. `prioBusy`/`prioMsg` drive the apply button + its note.
  prioInput = $state<Record<string, string>>({});
  prioFieldErr = $state<Record<string, string>>({});
  prioBusy = $state<Record<string, boolean>>({});
  prioMsg = $state<Record<string, string>>({});
  prioErr = $state<Record<string, string>>({});

  prioDefault(q: string): number {
    return this.summary?.priorities?.[q] ?? 0;
  }

  // The input's text: the user's pending edit, else the configured default.
  prioText(q: string): string {
    return this.prioInput[q] ?? String(this.prioDefault(q));
  }

  // Parsed pending value, or null (with the field error set) when invalid.
  prioParse(q: string): number | null {
    const n = intOrNull(this.prioText(q), { min: PRIO_MIN, max: PRIO_MAX });
    this.prioFieldErr[q] = n === null ? `Enter a whole number from ${PRIO_MIN} to ${PRIO_MAX}.` : "";
    return n;
  }

  // ± buttons step from the parsed value (or the default when the box holds
  // something unparsable), clamped to the range.
  prioStep(q: string, delta: number) {
    const base = intOrNull(this.prioText(q), { min: PRIO_MIN, max: PRIO_MAX }) ?? this.prioDefault(q);
    this.prioInput[q] = String(Math.max(PRIO_MIN, Math.min(PRIO_MAX, base + delta)));
    this.prioFieldErr[q] = "";
  }

  async applyPriority(q: string) {
    if (this.prioBusy[q]) return;
    const priority = this.prioParse(q);
    if (priority === null) return;
    this.prioInput[q] = String(priority);
    this.prioBusy[q] = true;
    this.prioMsg[q] = "";
    this.prioErr[q] = "";
    try {
      const r = await setJobPriority(q, priority);
      // Apply is a one-shot re-prioritisation of the queue's PENDING jobs; the
      // configured default for new jobs is unchanged (B37).
      this.prioMsg[q] =
        r.updated === 0
          ? `no pending jobs to re-prioritise; new jobs still use the default ${this.prioDefault(q)}`
          : `${r.updated} pending job${r.updated === 1 ? "" : "s"} set to ${priority}; new jobs still use the default ${this.prioDefault(q)}`;
      await this.refresh({ force: true });
    } catch (e) {
      this.prioErr[q] = `failed: ${errorMessage(e)}`;
    } finally {
      this.prioBusy[q] = false;
    }
  }

  // --- throughput -----------------------------------------------------------
  readonly #rateSamples: Record<string, RateSample[]> = {};
  rates = $state<Record<string, number | null>>({});

  // Cumulative-counter deltas for the I/O + network tiles: keep the previous
  // snapshot + timestamp; the displayed rate is (Δbytes / Δt) between consecutive
  // polls. First poll shows "—"; a negative delta (counter reset / device change)
  // skips that sample but still re-baselines so the next delta is correct.
  #prevIo: { read: number; write: number; t: number } | null = null;
  ioRate = $state<{ read: number; write: number } | null>(null);
  #prevNet: { rx: number; tx: number; t: number } | null = null;
  netRate = $state<{ rx: number; tx: number } | null>(null);

  // Append a sample for `key` and recompute its per-second rate (jobsRate.ts).
  #recordRate(key: string, done: number) {
    const arr = pushSample(this.#rateSamples[key] ?? [], Date.now(), done, RATE_OPTS);
    this.#rateSamples[key] = arr;
    this.rates[key] = rateOf(arr);
  }

  // ETA string for a queue backlog: "0" when empty, "—" when the rate is
  // unknown, "stalled" at a zero rate, else depth / rate.
  queueEta(key: string, depth: number): string {
    return etaFor(depth, this.rates[key] ?? null);
  }

  // Rolling completion rate for a key, expressed per MINUTE (null with <2 samples).
  ratePerMin(key: string): number | null {
    const r = this.rates[key];
    return r == null ? null : r * 60;
  }

  // Compute I/O + network B/s from the cumulative counters between two polls.
  // Skips a sample on a negative delta (counter reset) but re-baselines so the
  // NEXT interval is correct; nulls the rate when the counters go away.
  #computeIoNet(s: JobsSummary) {
    const t = Date.now();
    const io = s.resources?.io ?? null;
    if (io) {
      const prevIo = this.#prevIo;
      if (prevIo) {
        const dt = (t - prevIo.t) / 1000;
        const dr = io.read_bytes - prevIo.read;
        const dw = io.write_bytes - prevIo.write;
        if (dt > 0 && dr >= 0 && dw >= 0) this.ioRate = { read: dr / dt, write: dw / dt };
      }
      this.#prevIo = { read: io.read_bytes, write: io.write_bytes, t };
    } else {
      this.#prevIo = null;
      this.ioRate = null;
    }
    const net = s.resources?.net ?? null;
    if (net) {
      const prevNet = this.#prevNet;
      if (prevNet) {
        const dt = (t - prevNet.t) / 1000;
        const dr = net.rx_bytes - prevNet.rx;
        const dtx = net.tx_bytes - prevNet.tx;
        if (dt > 0 && dr >= 0 && dtx >= 0) this.netRate = { rx: dr / dt, tx: dtx / dt };
      }
      this.#prevNet = { rx: net.rx_bytes, tx: net.tx_bytes, t };
    } else {
      this.#prevNet = null;
      this.netRate = null;
    }
  }

  // --- scheduled maintenance -------------------------------------------------
  maint = $state<MaintenanceTask[]>([]);
  #maintFetched = 0;
  maintBusy = $state<Record<string, boolean>>({});
  // Success notes (flashed) and "already queued" notes (kept until the next
  // action on that task).
  maintMsg = $state<Record<string, string>>({});
  // A task's failed Run now / schedule save; persists until dismissed or retried.
  maintErr = $state<Record<string, string>>({});
  editKey = $state<string | null>(null);
  editCron = $state("");
  cronErr = $state("");

  async refreshMaint(force = false) {
    if (!force && Date.now() - this.#maintFetched < MAINT_POLL_MS) return;
    try {
      this.maint = (await listMaintenance()).tasks;
      this.#maintFetched = Date.now();
      this.#settleBackup({ ok: true, lastRun: this.maint.find((t) => t.key === "backup_now")?.last_run });
    } catch {
      // best-effort panel; the summary error banner covers hard API loss. A
      // tracked backup counts this as an unknown check (never "finished").
      this.#settleBackup({ ok: false });
    }
  }

  readonly #flashTimers = new Set<ReturnType<typeof setTimeout>>();
  #flashMaint(key: string, msg: string) {
    this.maintMsg[key] = msg;
    const id = setTimeout(() => {
      this.#flashTimers.delete(id);
      if (this.maintMsg[key] === msg) this.maintMsg[key] = "";
    }, 6000);
    this.#flashTimers.add(id);
  }

  async maintRun(t: MaintenanceTask) {
    this.maintBusy[t.key] = true;
    this.maintErr[t.key] = "";
    this.maintMsg[t.key] = "";
    try {
      const r = await runMaintenance(t.key);
      this.#flashMaint(t.key, r.job_id != null ? `queued (job ${r.job_id})` : "queued");
      await this.refreshMaint(true);
    } catch (e) {
      if (errorStatus(e) === 409) {
        // Already queued/running, or a task that ticks on its own: the
        // server's reason is a note, not a failure (B49).
        this.maintMsg[t.key] = errorMessage(e);
        await this.refreshMaint(true);
      } else {
        this.maintErr[t.key] = errorMessage(e, { verb: "run maintenance tasks" });
      }
    } finally {
      this.maintBusy[t.key] = false;
    }
  }

  // The cron editor renders below the table (rowPanel.ts): opening focuses it,
  // a save that closes it returns focus to the row's Edit button.
  cronPanelId(key: string): string {
    return `${this.#uid}-cron-${key}`;
  }

  maintEditToggle(t: MaintenanceTask) {
    if (this.editKey === t.key) {
      this.editKey = null;
      return;
    }
    this.editKey = t.key;
    this.editCron = t.cron ?? "";
    this.cronErr = "";
    void focusPanel(this.cronPanelId(t.key));
  }

  // Save from the editor: a cron is checked client-side first (same parser as
  // the schedule previews); a blank box means "reset to default", which is
  // confirmed rather than implied (B49).
  async maintSaveCron(t: MaintenanceTask) {
    const cron = this.editCron.trim();
    if (cron) {
      this.cronErr = cronProblem(cron) ?? "";
      if (this.cronErr) return;
      await this.maintSave(t, { cron });
      return;
    }
    this.cronErr = "";
    const ok = await confirm({
      title: "Reset to the default schedule?",
      message: t.default_cron
        ? `The cron box is empty. Saving drops the custom schedule and ${t.title} goes back to its default (${t.default_cron} (${t.server_timezone})).`
        : `The cron box is empty. Saving drops the schedule; ${t.title} has no default, so it will only run when triggered.`,
      confirmLabel: "Reset to default",
    });
    if (ok) await this.maintSave(t, { cron: null });
  }

  async maintSave(t: MaintenanceTask, body: { cron?: string | null; enabled?: boolean }) {
    this.maintBusy[t.key] = true;
    this.maintErr[t.key] = "";
    this.maintMsg[t.key] = "";
    try {
      const updated = await updateMaintenance(t.key, body);
      this.maint = this.maint.map((x) => (x.key === t.key ? updated : x));
      if ("cron" in body) {
        this.editKey = null;
        this.cronErr = "";
        void focusRowButton("data-cron-for", t.key);
      }
      this.#flashMaint(t.key, "saved — applies within a minute");
    } catch (e) {
      this.maintErr[t.key] = errorMessage(e, { verb: "change maintenance settings" });
    } finally {
      this.maintBusy[t.key] = false;
    }
  }

  // --- BK-T3 in-app backup ----------------------------------------------------
  // Fetched on its own 30s throttle with its own error state, so a failing
  // maintenance list no longer hides it (B27).
  backups = $state<BackupBundle[]>([]);
  /** The list was answered once, or failed: until then nothing is known. */
  backupsLoaded = $state(false);
  backupNote = $state("");
  backupDir = $state("");
  backupKeep = $state(0);
  #backupsFetched = 0;
  backupsError = $state("");
  backupBusy = $state(false);
  backupMsg = $state("");
  backupError = $state("");
  downloadError = $state<{ name: string; message: string } | null>(null);

  async refreshBackups(force = false) {
    if (!this.showBackups) return;
    if (!force && Date.now() - this.#backupsFetched < MAINT_POLL_MS) return;
    this.#backupsFetched = Date.now();
    try {
      const r = await listBackups();
      this.backups = r.bundles;
      this.backupNote = r.incomplete_note;
      this.backupDir = r.dir;
      this.backupKeep = r.keep;
      this.backupsError = "";
    } catch (e) {
      this.backupsError = errorStatus(e) === 403 ? "" : errorMessage(e, { verb: "list backups" });
    } finally {
      this.backupsLoaded = true;
    }
  }

  // A backup job is queued or running: from the maintenance registry (which
  // also sees a scheduled or other-tab backup), or from our own click / a 409
  // "already queued" until its outcome is known (backupTrack.ts).
  backupTrack = $state<BackupTrack | null>(null);
  #backupTimer: ReturnType<typeof setTimeout> | undefined;
  #destroyed = false;
  backupActive = $derived(
    this.backupTrack !== null || inProgress(this.maint.find((t) => t.key === "backup_now")),
  );

  // After each registry fetch (or failed fetch): settle the tracked job when
  // its outcome is known, then keep the 3 s poll armed while anything is
  // pending.
  #settleBackup(fetched: BackupFetch) {
    if (this.backupTrack) {
      const v = assessBackup(this.backupTrack, fetched);
      if (v.kind === "pending") {
        this.backupTrack = v.track;
      } else {
        this.backupTrack = null;
        this.backupMsg = "";
        this.backupError = "";
        if (v.kind === "finished") this.backupMsg = "backup finished";
        else if (v.kind === "cancelled") this.backupMsg = "backup cancelled";
        else if (v.kind === "ended") this.backupMsg = `backup job ended (${v.status})`;
        else if (v.kind === "failed") this.backupError = BACKUP_JOB_FAILED;
        else
          this.backupError = `Lost track of the backup: ${v.checks} status checks in a row told us nothing. It may still be running — refresh to check.`;
        void this.refreshBackups(true); // the finished bundle
      }
    }
    this.#armBackupPoll();
  }

  #armBackupPoll() {
    if (this.backupActive && !this.#backupTimer && !this.#destroyed) {
      this.#backupTimer = setTimeout(() => void this.#backupTick(), BACKUP_POLL_MS);
    }
  }

  async #backupTick() {
    this.#backupTimer = undefined;
    if (this.#destroyed) return;
    // Paused while the tab is hidden (as polling.ts): the timer keeps ticking
    // cheaply, but no request goes out and no check is counted.
    if (document.visibilityState === "hidden") {
      this.#armBackupPoll();
      return;
    }
    await Promise.all([this.refreshMaint(true), this.refreshBackups(true)]);
    if (this.#destroyed) return;
    this.#armBackupPoll();
  }

  async backupNow() {
    if (this.backupBusy || this.backupActive) return;
    this.backupBusy = true;
    this.backupMsg = "";
    this.backupError = "";
    try {
      const r = await runBackup();
      this.backupMsg = r.job_id != null ? `queued (job ${r.job_id})` : "queued";
      // The dump runs on the worker; follow its job until it ends.
      this.backupTrack = startTrack(r.job_id);
      await this.refreshMaint(true);
    } catch (e) {
      if (errorStatus(e) === 409) {
        // Already queued/running (scheduled or another tab): follow that one;
        // its outcome replaces this note.
        this.backupMsg = errorMessage(e);
        this.backupTrack = startTrack(null);
        await this.refreshMaint(true);
      } else {
        this.backupError = errorMessage(e, { verb: "run a backup" });
      }
    } finally {
      this.backupBusy = false;
    }
  }

  async backupDownload(b: BackupBundle) {
    this.downloadError = null;
    try {
      await downloadBackup(b.name);
    } catch (e) {
      this.downloadError = { name: b.name, message: errorMessage(e, { verb: "download backups" }) };
    }
  }

  // --- refresh ----------------------------------------------------------------
  // A forced refresh asks for a full run before the forced gate call; the run
  // that starts next takes it (several requests before it starts collapse
  // into one full run). A plain call (the poll, the Refresh button) loads the
  // summary plus the visible sub's parts.
  #wantFull = false;
  #takeKind(): RefreshKind {
    const k: RefreshKind = this.#wantFull ? "full" : "poll";
    this.#wantFull = false;
    return k;
  }

  // One refresh at a time (refreshGate.ts): a poll tick during a refresh
  // joins it; an action's `refresh({ force: true })` queues one trailing run
  // so its result is always reflected (B26).
  readonly #gate = refreshGate(async () => {
    const parts = refreshParts(this.#takeKind(), this.#sub());
    this.loading = true;
    try {
      this.error = "";
      const s = await jobsSummary();
      this.summary = s;
      this.lastUpdated = Date.now();
      this.#recordRate("extract", s.extract.done);
      this.#recordRate("thumbs", s.thumbs?.queue?.succeeded ?? 0);
      this.#computeIoNet(s);
      await this.#loadParts(parts);
    } catch (e) {
      this.error = errorMessage(e);
    } finally {
      this.loading = false;
    }
  });

  /** The poller's call: a refresh in which any part failed that reports
   *  through `error` (the summary, or the failures page: both throw inside
   *  the gate's try) rejects, so the poller counts it towards its error
   *  backoff. Maintenance is best-effort (swallowed, 30 s throttle) and
   *  backups keep their own `backupsError`; neither counts. refresh() itself
   *  never rejects; the page shows `error`. */
  #poll(): Promise<void> {
    return pollResult(this.refresh(), () => this.error);
  }

  refresh(opts: RefreshOpts = {}): Promise<void> {
    if (opts.force) this.#wantFull = true;
    return this.#gate(opts);
  }

  // The non-summary parts, together: none waits for another. Maintenance and
  // backups keep their own 30 s throttles; backups has its own error state.
  async #loadParts(parts: ReadonlySet<JobsPart>) {
    await Promise.all([
      parts.has("failures") ? this.#refreshFailures() : undefined,
      parts.has("maint") ? this.refreshMaint() : undefined,
      parts.has("backups") ? this.refreshBackups() : undefined,
    ]);
  }

  // FIX-8 — pull the current failures page. Clamps the offset back into range if
  // rows aged out (retention purge) or were cleared under us between polls.
  // Last-request-wins, so a pager click racing the 4s poll cannot land an
  // older page over a newer one.
  readonly #failuresLoader = latest(async (signal, offset: number) => {
    let page = await failedJobs(FAILED_PAGE, offset, signal);
    if (offset > 0 && offset >= page.total) {
      offset = Math.max(0, (Math.ceil(page.total / FAILED_PAGE) - 1) * FAILED_PAGE);
      page = await failedJobs(FAILED_PAGE, offset, signal);
    }
    return { page, offset };
  });

  async #refreshFailures() {
    const r = await this.#failuresLoader.run(this.failuresOffset);
    if (r === undefined) return;
    this.failures = r.page.items;
    this.failuresTotal = r.page.total;
    this.failuresOffset = r.offset;
  }

  async failuresPage(delta: number) {
    this.failuresOffset = Math.max(0, this.failuresOffset + delta * FAILED_PAGE);
    this.failuresError = "";
    try {
      await this.#refreshFailures();
    } catch (e) {
      this.failuresError = errorMessage(e);
    }
  }

  async clearFailed() {
    if (this.clearingFailed) return;
    const ok = await confirm({
      title: "Clear failed job history?",
      message: `Clear all ${this.failuresTotal} failed job record(s)?`,
      details: ["This only removes the history rows", "It does not affect queued or running work"],
      confirmLabel: "Clear history",
      tone: "danger",
    });
    if (!ok) return;
    this.clearingFailed = true;
    this.clearFailedError = "";
    try {
      await clearFailedJobs();
      this.failuresOffset = 0;
      await this.refresh({ force: true });
    } catch (e) {
      this.clearFailedError = `Clear failed: ${errorMessage(e, { verb: "clear failed jobs" })}`;
    } finally {
      this.clearingFailed = false;
    }
  }

  // --- header actions -----------------------------------------------------------
  // Global maintenance MODE (2026-08-09): toggle + banner state. (Distinct
  // from `maintBusy` above, which is the per-task busy map of the maintenance
  // SCHEDULES panel.)
  modeBusy = $state(false);
  modeError = $state("");

  async toggleMaintenance() {
    if (this.modeBusy) return;
    const active = this.summary?.maintenance?.active ?? false;
    let reason: string | undefined;
    if (!active) {
      // The note is optional free text (no parse rule): blank means none.
      const input = await promptText({
        title: "Enter maintenance mode?",
        message:
          "Suspends scan/maintenance/report scheduling and tells agents to pause replication (they keep scanning locally). Safety reapers and alerts keep running.",
        label: "Optional note shown while active",
        placeholder: "leave blank for none",
        confirmLabel: "Enter maintenance mode",
        required: false,
      });
      if (input === null) return; // cancelled
      reason = input || undefined;
    }
    this.modeBusy = true;
    this.modeError = "";
    try {
      await setMaintenanceMode(!active, reason);
      await this.refresh({ force: true });
    } catch (e) {
      this.modeError = `Maintenance mode: ${errorMessage(e, { verb: "change maintenance mode" })}`;
    } finally {
      this.modeBusy = false;
    }
  }

  async reap() {
    if (this.reaping) return;
    this.reaping = true;
    this.reapMsg = "";
    this.reapError = "";
    try {
      const r: ReapResult = await reapStalledJobs();
      this.reapMsg =
        r.reaped === 0 && r.pruned_workers === 0
          ? "No stuck jobs"
          : `Cleared ${r.reaped} stuck job${r.reaped === 1 ? "" : "s"} (${r.retried} will run again, ${r.failed} failed) and ${r.pruned_workers} lost worker${r.pruned_workers === 1 ? "" : "s"}`;
      await this.refresh({ force: true });
    } catch (e) {
      this.reapError = `Could not clear stuck jobs: ${errorMessage(e)}`;
    } finally {
      this.reaping = false;
    }
  }

  // --- lifecycle ------------------------------------------------------------------
  #poller: Poller | undefined;
  #shownSub: JobsSub | null | undefined = undefined;

  /** The shell calls this with every `sub` it renders. The first call does the
   *  first load and starts the poller; a later switch loads the newly visible
   *  sub's parts at once (throttles as usual) instead of waiting for a tick. */
  show(sub: JobsSub | null) {
    if (this.#destroyed) return;
    if (this.#shownSub === undefined) {
      this.#shownSub = sub;
      void this.refresh();
      // Poll only while the tab is the visible foreground document; the helper
      // also refreshes immediately when the tab is brought back. The period
      // is read from the latest summary before every tick (busy 4 s / idle
      // 15 s); the poll goes through the same gate, so forced full runs and
      // the per-sub parts are untouched by the cadence.
      this.#poller = usePolling(() => this.#poll(), () => jobsPollInterval(this.summary));
      return;
    }
    if (sub === this.#shownSub) return;
    this.#shownSub = sub;
    // Outside the gate: a poll in flight started for the previous sub and
    // would not load these parts.
    void this.#loadParts(new Set(partsForSub(sub))).catch((e) => {
      this.error = errorMessage(e);
    });
  }

  destroy() {
    this.#destroyed = true;
    this.#poller?.stop();
    this.#failuresLoader.cancel();
    clearTimeout(this.#backupTimer);
    for (const id of this.#flashTimers) clearTimeout(id);
  }
}

/** Context key for the Jobs controller; use `jobsContext` for typed access. */
export const JOBS_CTX: unique symbol = Symbol("jobs-controller");

/** Typed context key for the Jobs controller (set once by the shell). */
export const jobsContext = {
  set: (c: JobsController): JobsController => setContext(JOBS_CTX, c),
  get: (): JobsController => getContext<JobsController>(JOBS_CTX),
};

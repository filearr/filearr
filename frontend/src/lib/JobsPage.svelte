<script lang="ts" module>
  // The System section's panels (features, updates, logs) are needed on that
  // sub only, so they load as their own chunk on its first visit. The import
  // is started once per app (as App.svelte's loadPage) and its settled module
  // is kept, so a revisit — even after the page remounts — renders at once
  // without passing through the await's "Loading…" state. Its h2 renders
  // outside, in the same update as `sub`, so App's focus lands on it.
  type SystemModule = typeof import("./jobs/SystemSection.svelte");
  let systemModule: Promise<SystemModule> | undefined;
  // $state: the first load flips the {#if} below from the await's pending
  // state to the section, which then mounts exactly once.
  let systemLoaded = $state<SystemModule | undefined>();
  function loadSystem(): Promise<SystemModule> {
    return (systemModule ??= import("./jobs/SystemSection.svelte").then((m) => (systemLoaded = m)));
  }
</script>

<script lang="ts">
  import { fmtClock, fmtDateTime } from "./format";
  import { onDestroy, untrack } from "svelte";
  import { allowedSubs } from "./access";
  import type { AuthPrincipal } from "./api";
  import { SUB_LABELS, isSubOf, subHash, type JobsSub, type Sub } from "./routes";
  import { Alert, Badge, Button, StateBlock, SubNav } from "./ui";
  import { JobsController, jobsContext } from "./jobs/JobsController.svelte";
  import QueuesSection from "./jobs/QueuesSection.svelte";
  import MaintenanceSection from "./jobs/MaintenanceSection.svelte";
  import BackupsSection from "./jobs/BackupsSection.svelte";

  // The Jobs page shell (P9). `sub` is the section App resolved from
  // `#/jobs/<sub>` and access.ts allows (routes.ts SUBROUTES). The header —
  // status, stalled count, the operator actions, the summary error and the
  // maintenance-mode banner — reads the jobs summary and stays above the
  // SubNav on every sub; each section mounts only its own content.
  //
  // One state owner (ruling 5): the JobsController created here holds every
  // piece of page state, the refresh gate, the poller, the failures loader,
  // the throughput samples and the backup-tracking timer, and is provided to
  // the sections through context. It stops all of them when the shell goes.
  // The section h2 (id="sub-heading") renders in the same update as `sub`
  // changes: App focuses it after one tick().
  let {
    me = null,
    authDisabled = false,
    sub = null,
  }: { me?: AuthPrincipal | null; authDisabled?: boolean; sub?: Sub | null } = $props();

  // App only passes a Jobs sub; anything else renders no section.
  const shown = $derived<JobsSub | null>(sub && isSubOf("jobs", sub) ? (sub as JobsSub) : null);

  const uid = $props.id();
  const c = jobsContext.set(
    new JobsController({
      access: () => ({ me, authDisabled }),
      sub: () => shown,
      uid,
    }),
  );

  // First call: the first load + the poller. A later sub switch loads the
  // newly visible sub's parts at once.
  $effect(() => {
    const s = shown;
    untrack(() => c.show(s));
  });

  onDestroy(() => c.destroy());

  const navItems = $derived(
    allowedSubs("jobs", me, authDisabled).map((s) => ({ value: s, label: SUB_LABELS[s], href: subHash("jobs", s) })),
  );
</script>

<div class="mt-4">
  <div class="flex flex-wrap items-center gap-3">
    <h2 class="text-lg font-semibold">Jobs</h2>
    <span class="flex items-center gap-1.5 text-xs text-muted">
      {#if c.loading}
        <span class="inline-block h-3 w-3 animate-spin rounded-full border-2 border-border-strong border-t-accent"
          aria-hidden="true"></span>
      {/if}
      {#if c.lastUpdated}updated {fmtClock(c.lastUpdated)}{#if c.loading} · refreshing…{/if}{:else}loading…{/if}
    </span>
    {#if c.summary && c.summary.stalled.total > 0}
      <span title="Jobs stranded in 'doing' by a dead/restarted worker — the reaper will requeue or fail them">
        <Badge tone="warn">{c.summary.stalled.total} stalled</Badge>
      </span>
    {/if}
    <div class="grow"></div>
    {#if c.reapMsg}<span class="text-xs text-muted">{c.reapMsg}</span>{/if}
    {#if c.canOperate && !c.summary}
      <!-- Holds the maintenance toggle's place until the summary says whether
           it shows, so the row does not re-wrap when it arrives (CLS). -->
      <Button size="sm" class="invisible" disabled aria-hidden="true">Enter maintenance mode</Button>
    {:else if c.canOperate && c.summary && !c.summary.maintenance?.active}
      <Button
        size="sm"
        onclick={() => c.toggleMaintenance()}
        disabled={c.modeBusy}
        title="Suspend all regular background processing (scan scheduling, nightly maintenance, report exports) and tell agents to pause replication — for long-running operator work like database maintenance. Safety reapers and alerts keep running.">
        {c.modeBusy ? "Switching…" : "Enter maintenance mode"}</Button>
    {/if}
    {#if c.canOperate}
      <Button
        size="sm"
        onclick={() => c.reap()}
        disabled={c.reaping}
        title="Requeue or fail jobs orphaned by a dead worker (also runs automatically every 5 minutes)">
        {c.reaping ? "Clearing…" : "Clear stuck jobs"}</Button>
    {/if}
    <Button size="sm" onclick={() => c.refresh()} disabled={c.loading}>Refresh</Button>
  </div>
  {#if c.reapError}
    <Alert tone="danger" class="mt-2" onDismiss={() => (c.reapError = "")}>{c.reapError}</Alert>
  {/if}
  {#if c.modeError}
    <Alert tone="danger" class="mt-2" onDismiss={() => (c.modeError = "")}>{c.modeError}</Alert>
  {/if}

  {#if c.summary}
    {#if c.error}
      <!-- A failed poll keeps the last summary on screen. -->
      <Alert tone="danger" class="mt-2" onDismiss={() => (c.error = "")}>{c.error}</Alert>
    {/if}

    <!-- Global maintenance-mode banner (2026-08-09): shown while the operator
         switch is active. Data piggybacks the jobs-summary poll. -->
    {#if c.summary.maintenance?.active}
      <Alert tone="info" class="mt-3">
        <div class="flex flex-wrap items-center gap-3">
          <div class="min-w-0 flex-1">
            <span class="font-semibold">Maintenance mode is active</span>
            {#if c.summary.maintenance.reason}
              <span class="text-current/80">— {c.summary.maintenance.reason}</span>
            {/if}
            {#if c.summary.maintenance.started_at}
              <span class="text-xs text-current/70">
                (since {fmtDateTime(c.summary.maintenance.started_at)})</span>
            {/if}
            <p class="mt-0.5 text-xs">
              Scan scheduling, nightly maintenance tasks and report exports are
              suspended; manual scans are refused; agents pause replication (their
              local scans continue and their backlog drains on exit). Stalled-job
              reaping and alert delivery keep running.
            </p>
          </div>
          {#if c.canOperate}
            <Button size="sm" class="shrink-0" onclick={() => c.toggleMaintenance()} disabled={c.modeBusy}>
              {c.modeBusy ? "Switching…" : "Exit maintenance mode"}</Button>
          {/if}
        </div>
      </Alert>
    {/if}
  {/if}

  <!-- First load: the summary query fans out over several tables and can
       take a few seconds on a large catalog, so say so instead of showing a
       header over nothing. A first-load failure takes its place. It renders
       below the SubNav, never above it, so the SubNav and the section heading
       stay put when the summary arrives (P9 ruling 11): on Queues, whose
       content is the summary, in its place with the content's height
       reserved; on the other subs, compact, after their own content. -->
  {#snippet firstLoad(reserve?: string, compact = false)}
    {#if c.error}
      <StateBlock state="error" message={c.error} onRetry={() => c.refresh()} {compact} />
    {:else}
      <StateBlock
        state="loading"
        {reserve}
        {compact}
        message="Loading job status — counting queues, scans and failures; this can take several seconds on a large catalog." />
    {/if}
  {/snippet}

  <SubNav class="mt-4" label="Jobs" current={shown ?? ""} items={navItems} />

  {#if shown}
    <section class="mt-6" aria-labelledby="sub-heading">
      <h2 id="sub-heading" tabindex="-1" class="text-lg font-semibold outline-none">{SUB_LABELS[shown]}</h2>
      {#if shown === "queues"}
        {#if !c.summary}{@render firstLoad("min-h-svh")}{/if}
        <QueuesSection />
      {:else if shown === "maintenance"}
        <MaintenanceSection />
      {:else if shown === "backups"}
        <BackupsSection />
      {:else if shown === "system"}
        {#if systemLoaded}
          <systemLoaded.default />
        {:else}
          {#await loadSystem()}
            <StateBlock state="loading" message="Loading…" reserve="min-h-[32rem] lg:min-h-96" />
          {:catch}
            <!-- As App's page loader: a deploy replaced the chunk this tab references. -->
            <StateBlock
              state="error"
              message="This section failed to load — Filearr may have been updated since this tab was opened."
              onRetry={() => location.reload()} />
          {/await}
        {/if}
      {/if}
      {#if shown !== "queues" && !c.summary && (shown !== "backups" || c.backupsLoaded)}
        {@render firstLoad(undefined, true)}
      {/if}
    </section>
  {:else if !c.summary}
    {@render firstLoad()}
  {/if}
</div>

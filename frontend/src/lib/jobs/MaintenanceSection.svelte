<script lang="ts">
  import { fmtDateTime, fmtDuration, fmtUtc, relTime } from "../format";
  import type { MaintenanceTask } from "../api";
  import { Alert, Badge, Button, DataTable, Field, Input, type Tone } from "../ui";
  import ElapsedTime from "./ElapsedTime.svelte";
  import { inProgress, jobsContext } from "./JobsController.svelte";

  // Jobs → Maintenance: the worker's scheduled housekeeping registry. The
  // tables are read for everyone; run/edit controls stay behind `canOperate`
  // (jobControls). State and actions live in the page's JobsController.
  const c = jobsContext.get();

  const MAINT_CATS: [MaintenanceTask["category"], string][] = [
    ["cleanup", "Cleanup"],
    ["integrity", "Data & search integrity"],
    ["monitors", "Monitors"],
    ["system", "System ticks"],
    ["ondemand", "On-demand"],
  ];

  function lastRunLabel(s: string): string {
    return (
      { succeeded: "ok", failed: "failed", doing: "running", todo: "queued" }[s] ?? s
    );
  }

  // Procrastinate's raw states; "todo" stays neutral as it always rendered.
  function lastRunTone(s: string): Tone {
    if (s === "succeeded") return "ok";
    if (s === "failed") return "danger";
    if (s === "doing") return "info";
    return "neutral";
  }
</script>

<!-- Scheduled-maintenance cells -->
{#snippet maintTaskCell(t: MaintenanceTask)}
  <span class="cursor-help font-medium underline decoration-dotted underline-offset-2" title={t.description}>{t.title}</span>
  {#if t.gate}
    <!-- The task's optional feature is off, so a run returns immediately.
         The queue keeps no task result, so this pre-flight gate state is the
         only explanation available for the 0-second run. -->
    <span class="ml-1" title={t.gate.reason}><Badge tone="warn">will no-op</Badge></span>
  {/if}
  {#if c.maintMsg[t.key]}
    <span class="ml-2 text-2xs text-muted">{c.maintMsg[t.key]}</span>
  {/if}
{/snippet}
{#snippet maintScheduleCell(t: MaintenanceTask)}
  {#if t.cron}
    <code class="rounded bg-surface-3 px-1.5 py-0.5 text-xs tabular-nums" title="Time zone: {t.timezone}">{t.cron}</code>
    {#if t.overridden}
      <span class="ml-1" title="Custom schedule — the registry default is {t.default_cron}"><Badge tone="info">custom</Badge></span>
    {:else if !t.editable}
      <span class="ml-1 text-2xs text-muted" title="This cadence is part of the task's semantics and cannot be changed.">fixed</span>
    {/if}
  {:else}
    <span class="text-xs text-muted">on demand</span>
  {/if}
  <!-- Carries the dimmed-row cue the table used to give a disabled task. -->
  {#if !t.enabled}<Badge class="ml-1">disabled</Badge>{/if}
{/snippet}
{#snippet maintNextCell(t: MaintenanceTask)}
  {#if t.next_run_at && t.enabled}
    <span class="tabular-nums text-muted" title={fmtUtc(t.next_run_at)}>{fmtDateTime(t.next_run_at)} · {relTime(t.next_run_at, c.clock)}</span>
  {:else}
    <span class="text-muted">—</span>
  {/if}
{/snippet}
{#snippet maintLastCell(t: MaintenanceTask)}
  {#if t.last_run}
    <Badge tone={lastRunTone(t.last_run.status)}>{lastRunLabel(t.last_run.status)}</Badge>
    {#if t.last_run.at}
      <span class="ml-1 tabular-nums text-muted" title={fmtUtc(t.last_run.at)}>{relTime(t.last_run.at)}</span>
    {/if}
    {#if t.last_run.status === "doing" && t.last_run.started_at}
      <span class="ml-1 tabular-nums text-muted" title="Elapsed so far">· <ElapsedTime start={t.last_run.started_at} /></span>
    {:else if t.last_run.duration_seconds != null}
      <span class="ml-1 tabular-nums text-muted" title="Wall time of the last completed run{t.last_run.started_at ? ` (started ${fmtDateTime(t.last_run.started_at)})` : ''}">· took {fmtDuration(t.last_run.duration_seconds)}</span>
    {/if}
  {:else}
    <span class="text-xs text-muted" title="No run within the job-history retention window (succeeded runs are kept ~48h).">no recent run</span>
  {/if}
{/snippet}
{#snippet maintActionsCell(t: MaintenanceTask)}
  <div class="flex flex-wrap justify-end gap-1">
    {#if t.runnable}
      <Button
        size="sm"
        onclick={() => c.maintRun(t)}
        disabled={c.maintBusy[t.key] || inProgress(t)}
        title={inProgress(t) ? "A run is already queued or running." : "Queue this task to run immediately (admin)."}>
        {c.maintBusy[t.key] ? "…" : "Run now"}</Button>
    {/if}
    {#if t.editable}
      <Button
        size="sm"
        aria-expanded={c.editKey === t.key}
        aria-controls={c.editKey === t.key ? c.cronPanelId(t.key) : undefined}
        data-cron-for={t.key}
        onclick={() => c.maintEditToggle(t)}
        disabled={c.maintBusy[t.key]}
        title="Change this task's cron schedule or disable it.">
        {c.editKey === t.key ? "Close" : "Edit"}</Button>
    {/if}
  </div>
{/snippet}

<!-- Scheduled maintenance: the worker's housekeeping registry, one table
     per category. Hover a task name for what it does; editable rows accept
     a cron override / disable (applied by the next scheduler tick, no
     restart) in an editor below their table; Run now defers the task
     immediately. -->
{#if c.maint.length > 0}
  <h3 class="mt-6 text-base font-semibold">Scheduled maintenance</h3>
  <p class="mt-1 text-xs text-muted">
    Housekeeping the worker runs on a schedule. Hover a task for what it does.
    Cleanup and integrity schedules are editable (cron, five fields) and
    apply within a minute — no restart. Times are in the server's time zone
    ({c.maint[0].server_timezone}); one you changed before keeps UTC until you save it
    again. Monitors and system ticks are fixed by
    design.
  </p>
  {#each MAINT_CATS as [cat, catLabel] (cat)}
    {@const rows = c.maint.filter((t) => t.category === cat)}
    {#if rows.length > 0}
      <h4 class="mt-4 text-2xs font-medium uppercase tracking-wide text-muted">{catLabel}</h4>
      <DataTable
        class="mt-1"
        caption="{catLabel} maintenance tasks"
        captionHidden
        columns={[
          { key: "title", label: "Task", cell: maintTaskCell },
          { key: "cron", label: "Schedule", cell: maintScheduleCell },
          { key: "next_run_at", label: "Next run", cell: maintNextCell },
          { key: "last_run", label: "Last run", cell: maintLastCell },
          ...(c.canOperate ? [{ key: "actions", label: "Actions", align: "right" as const, cell: maintActionsCell }] : []),
        ]}
        {rows}
        rowKey={(t) => t.key}
      />
      {#each rows as t (t.key)}
        {#if c.editKey === t.key}
          <section
            id={c.cronPanelId(t.key)}
            tabindex="-1"
            aria-label="Edit schedule — {t.title}"
            class="mt-2 rounded-control border border-border bg-surface-2 px-3 py-2">
            <div class="flex flex-wrap items-end gap-2">
              <Field
                label="cron ({t.server_timezone}) — {t.title}"
                hint="five fields: min hour day month weekday — e.g. “0 4 * * *” = daily 04:00; empty = reset to default{t.overridden && t.timezone !== t.server_timezone ? `. Saving turns this ${t.timezone} time into a ${t.server_timezone} time` : ""}"
                error={c.cronErr || undefined}>
                <Input
                  size="sm"
                  class="font-mono"
                  bind:value={c.editCron}
                  oninput={() => (c.cronErr = "")}
                  placeholder={t.default_cron ?? ""} />
              </Field>
              <Button
                size="sm"
                onclick={() => c.maintSaveCron(t)}
                disabled={c.maintBusy[t.key]}>Save</Button>
              {#if t.overridden}
                <Button
                  size="sm"
                  onclick={() => c.maintSave(t, { cron: null })}
                  disabled={c.maintBusy[t.key]}
                  title="Drop the override and return to the default schedule ({t.default_cron}).">Reset to default</Button>
              {/if}
              <Button
                size="sm"
                onclick={() => c.maintSave(t, { enabled: !t.enabled })}
                disabled={c.maintBusy[t.key]}
                title={t.enabled ? "Stop scheduling this task (it can still be run manually)." : "Resume the schedule."}>
                {t.enabled ? "Disable schedule" : "Enable schedule"}</Button>
            </div>
          </section>
        {/if}
        {#if c.maintErr[t.key]}
          <Alert tone="danger" class="mt-2" onDismiss={() => (c.maintErr[t.key] = "")}>{t.title}: {c.maintErr[t.key]}</Alert>
        {/if}
      {/each}
    {/if}
  {/each}
{/if}

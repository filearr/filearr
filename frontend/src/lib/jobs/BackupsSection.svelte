<script lang="ts">
  import { fmtBytes, relTime } from "../format";
  import type { BackupBundle } from "../api";
  import { Alert, Badge, Button, DataTable, StateBlock } from "../ui";
  import { subHash } from "../routes";
  import { BACKUP_JOB_FAILED, jobsContext } from "./JobsController.svelte";

  // Jobs → Backups (admin only: access.ts SUB_PANEL "jobs/backups"). The
  // section heading replaces the old "Backups" h3. State, the backup job
  // tracking and its 3 s timer live in the page's JobsController, so a
  // tracked backup keeps settling while another sub is open.
  const c = jobsContext.get();
</script>

<!-- Backup cells -->
{#snippet bundleNameCell(b: BackupBundle)}<span class="font-mono text-xs">{b.name}</span>{/snippet}
{#snippet bundleTakenCell(b: BackupBundle)}<span class="text-xs text-muted">{b.created_at ? relTime(b.created_at) : "—"}</span>{/snippet}
{#snippet bundleItemsCell(b: BackupBundle)}<span class="text-xs">{b.item_count ?? "—"}</span>{/snippet}
{#snippet bundleSizeCell(b: BackupBundle)}<span class="text-xs">{fmtBytes(b.bytes)}</span>{/snippet}
{#snippet bundleCoversCell(b: BackupBundle)}
  <!-- Never render a partial bundle as simply "ok": the missing pieces are
       named on the row an operator is about to trust. -->
  <Badge tone={b.complete ? "ok" : "warn"}>{b.complete ? "full" : "database only"}</Badge>
  {#if !b.complete}
    <span class="ml-1 text-xs text-muted">not included: {b.missing.join(", ")}</span>
  {/if}
{/snippet}
{#snippet bundleActionsCell(b: BackupBundle)}
  <Button
    size="sm"
    onclick={() => c.backupDownload(b)}
    title="Download this bundle's Postgres dump. Keep it OFF this box — a backup on the volume it protects is not a backup.">
    Download</Button>
{/snippet}

<!--
  BK-T3 backups. The honest caveat is rendered ABOVE the button, not in a
  tooltip and not only in the manual: an operator who believes this button
  produces a disaster-recovery backup will discover otherwise at the worst
  possible moment. `incomplete_note` comes from the backend
  (filearr.backup.INCOMPLETE_NOTE) so the wording here can never drift from
  the wording in the manifest inside the bundle.
-->
{#if c.showBackups && !c.backupsLoaded}
  <!-- The caveat and the folder line come with the list; drawing the rest before
       them made the page jump, and called the list empty. -->
  <StateBlock state="loading" message="Loading backups…" reserve="min-h-svh" />
{:else if c.showBackups}
  <!-- Standing caveat, not news: no live role (it was role="note"). -->
  <Alert tone="warn" class="mt-2" live={false}>
    <p class="text-xs">
      <span class="font-semibold">This is not, on its own, a disaster-recovery backup.</span>
      {c.backupNote ||
        "A backup taken inside the container cannot include the host .env (which holds FILEARR_SECRET_KEY) or the step-ca volume. Restoring this dump under a different secret key succeeds while leaving every encrypted alert-channel secret permanently undecryptable. Copy .env and the step-ca volume separately, or run scripts/backup.sh on the host, which does both."}
    </p>
  </Alert>
  <div class="mt-2 flex flex-wrap items-center gap-3">
    <Button
      size="sm"
      onclick={() => c.backupNow()}
      disabled={c.backupBusy || c.backupActive}
      title={c.backupActive
        ? "A backup is queued or running; the list refreshes until it finishes."
        : "Queue a pg_dump + manifest bundle into the config volume (admin). Runs on the worker; the bundle appears below when it finishes."}>
      {c.backupBusy ? "…" : c.backupActive ? "Backing up…" : "Back up now"}</Button>
    {#if c.backupDir}
      <span class="text-xs text-muted">
        {c.backupDir} · keeping the newest {c.backupKeep}
      </span>
    {/if}
    {#if c.backupMsg}<span class="text-xs text-muted" role="status">{c.backupMsg}</span>{/if}
  </div>
  {#if c.backupsError}
    <Alert tone="danger" class="mt-2" onDismiss={() => (c.backupsError = "")}>{c.backupsError}</Alert>
  {/if}
  {#if c.backupError}
    <Alert tone="danger" class="mt-2" onDismiss={() => (c.backupError = "")}>
      {#if c.backupError === BACKUP_JOB_FAILED}
        <!-- Failed jobs lives on the Queues sub: link to it. -->
        The backup job failed; its error is in Failed jobs on the
        <a class="underline hover:text-accent-text" href={subHash("jobs", "queues")}>Queues</a> tab.
      {:else}{c.backupError}{/if}
    </Alert>
  {/if}
  <DataTable
    class="mt-2"
    caption="Backup bundles"
    captionHidden
    columns={[
      { key: "name", label: "Bundle", cell: bundleNameCell },
      { key: "created_at", label: "Taken", cell: bundleTakenCell },
      { key: "item_count", label: "Items", align: "right", cell: bundleItemsCell },
      { key: "bytes", label: "Size", align: "right", cell: bundleSizeCell },
      { key: "complete", label: "Covers", cell: bundleCoversCell },
      { key: "actions", label: "Actions", align: "right", cell: bundleActionsCell },
    ]}
    rows={c.backups}
    rowKey={(b) => b.name}
    emptyMessage="No bundles yet. Back up now to write one; bundles live on the config volume, so download them or take them off the box another way. See the manual for the full restore procedure and for what else must be backed up."
  />
  {#if c.downloadError}
    <Alert tone="danger" class="mt-2" onDismiss={() => (c.downloadError = null)}>
      {c.downloadError.name}: {c.downloadError.message}
    </Alert>
  {/if}
{/if}

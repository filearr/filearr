<script lang="ts">
  import { fmtDateTime } from "../format";
  import { Alert, Badge, Button, DataTable, Field, Input } from "../ui";
  import { MAX_ROLLOUT_TIERS, describeRollout, tierEtaMinutes } from "../configGroups";
  import { agentsContext, type RolloutRow } from "./AgentsController.svelte";

  // Agents → Rollouts (P9 4b): the phased binary release rollout form and the
  // live rollouts table (configuration and release). Moved verbatim from the
  // page.
  const c = agentsContext.get();

  function fmt(iso: string | null): string {
    return iso ? fmtDateTime(iso) : "—";
  }
  /** Countdown to a FUTURE timestamp, to the minute ("in 2h 15m"), with a
   *  "due now" floor — finer than the shared `relTime`'s "in 2 h". */
  function untilTime(iso: string | null): string {
    if (!iso) return "—";
    const s = Math.floor((new Date(iso).getTime() - c.now) / 1000);
    if (s <= 0) return "due now";
    if (s < 60) return `in ${s}s`;
    const m = Math.floor(s / 60);
    if (m < 60) return `in ${m}m`;
    const h = Math.floor(m / 60);
    if (h < 24) return `in ${h}h ${m % 60}m`;
    return `in ${Math.floor(h / 24)}d ${h % 24}h`;
  }
</script>

<!-- ---- rollouts-in-flight table cells --------------------------------------- -->
{#snippet rolloutGroupCell(row: RolloutRow)}
  {#if row.kind === "config"}
    <span class="font-medium">{row.r.group_name}</span>
  {:else}
    <span title="A phased BINARY rollout: while it is live, central offers this version only to agents inside the active tier's bucket range. Cancel = stop offering (nothing rolls back)."><Badge tone="accent">release</Badge></span>
  {/if}
{/snippet}

{#snippet rolloutTargetCell(row: RolloutRow)}
  {#if row.kind === "config"}
    <span
      class="tabular-nums text-muted"
      title="The group version this rollout is delivering. The group's current_version is unchanged until the last tier completes, so uncovered agents keep receiving the old one.">v{row.r.target_version}</span>
  {:else}
    <span class="font-mono text-xs text-muted">{row.r.release_version}</span>
  {/if}
{/snippet}

{#snippet rolloutProgressCell(row: RolloutRow)}
  <span class="text-muted">{describeRollout(row.r)}</span>
{/snippet}

{#snippet rolloutCoveredCell(row: RolloutRow)}
  <span
    class="tabular-nums text-muted"
    title={row.kind === "config"
      ? "Share of the fleet whose agent-id hash bucket is inside the active tier. Membership in the bucket is stable, so an agent never flaps in and out between polls."
      : undefined}>{row.r.covered_percent}%</span>
{/snippet}

{#snippet rolloutNextCell(row: RolloutRow)}
  <span
    class="text-muted"
    title={row.kind !== "config"
      ? undefined
      : row.r.next_promotion_at
        ? "When the engine widens to the next tier on its own. Promote now to skip the remaining wait."
        : "No further tier is scheduled — this rollout finishes at its current tier."}>
    {#if row.r.next_promotion_at}
      {untilTime(row.r.next_promotion_at)} · {fmt(row.r.next_promotion_at)}
    {:else if row.r.status === "scheduled"}
      {#if row.kind === "config"}
        starts {fmt(row.r.starts_at)}
      {:else}
        starts {row.r.starts_at ? fmt(row.r.starts_at) : "next tick"}
      {/if}
    {:else}
      —
    {/if}
  </span>
{/snippet}

{#snippet rolloutActionsCell(row: RolloutRow)}
  <div class="flex flex-wrap justify-end gap-1">
    {#if row.kind === "config"}
      {@const r = row.r}
      {#if r.status === "running"}
        <Button
          size="sm"
          variant="ghost"
          disabled={c.rolloutBusy[r.id]}
          title="Advance to the next tier immediately instead of waiting out its delay."
          onclick={() => c.promoteRollout(r)}>promote now</Button>
      {/if}
      <Button
        size="sm"
        variant="danger"
        disabled={c.rolloutBusy[r.id]}
        title="Stop the rollout. The group stays on its current version, so agents already covered roll BACK to it on their next poll."
        onclick={() => c.cancelRollout(r)}>cancel</Button>
    {:else}
      {@const r = row.r}
      {#if r.status === "running"}
        <Button size="sm" variant="ghost" disabled={c.rolloutBusy[r.id]} onclick={() => c.promoteRelRollout(r)}>promote now</Button>
      {/if}
      <Button
        size="sm"
        variant="danger"
        disabled={c.rolloutBusy[r.id]}
        title="Stop OFFERING this version to agents not yet covered. Nothing rolls back — a binary already swapped in stays."
        onclick={() => c.cancelRelRollout(r)}>cancel</Button>
    {/if}
  </div>
  {#if c.rolloutErr[row.r.id]}
    <Alert tone="danger" class="mt-1 text-left" onDismiss={() => (c.rolloutErr[row.r.id] = "")}>{c.rolloutErr[row.r.id]}</Alert>
  {/if}
{/snippet}

<!-- Live rollouts. Only rendered when something is in flight: an empty card
     would be permanent furniture for a feature most fleets use rarely, and
     "no rollouts" is already the visible state of the groups table. -->
<div class="mt-4 flex flex-wrap items-center gap-3">
  <Button
    title="Phase a NEW agent binary through the fleet in tiers (e.g. 10% now, 50% in an hour, everyone an hour later) instead of every agent taking it on its next poll. Uses the same stable agent-id buckets as configuration rollouts. auto_update, the update window and update_not_before still gate first; the per-agent update action still bypasses everything."
    onclick={c.openRelForm}>Phased release rollout…</Button>
  {#if c.offerableVersions.length}
    <span class="text-xs text-muted">central is currently offering: {c.offerableVersions.join(", ")}</span>
  {:else}
    <span class="text-xs text-muted">no agent is behind central's version right now</span>
  {/if}
</div>
{#if c.relFormOpen}
  <div class="mt-3 rounded-panel border border-border p-4">
    <div class="flex flex-wrap items-end gap-3">
      <Field label="version" class="w-56">
        <Input
          class="font-mono"
          list="offerable-versions"
          title="A version central can offer: its baked agent version (shown above) or an uploaded signed release. Anything else is refused."
          bind:value={c.relVersion} />
      </Field>
      <datalist id="offerable-versions">
        {#each c.offerableVersions as v (v)}<option value={v}></option>{/each}
      </datalist>
      <Field label="start at (optional)" class="w-56">
        <Input
          type="datetime-local"
          title="When the first tier activates. Blank starts at central's next minute tick. Interpreted in this browser's timezone and sent as UTC."
          bind:value={c.relStartsAt} />
      </Field>
    </div>
    {#each c.relTiers as t, i (i)}
      <div class="mt-2 flex flex-wrap items-end gap-2">
        <span class="pb-1.5 text-xs text-muted">Tier {i + 1}</span>
        <Field label="percent" class="w-24">
          <Input type="number" min="1" max="100" bind:value={t.percent} />
        </Field>
        <Field label="delay (minutes)" class="w-28">
          <Input type="number" min="0" bind:value={t.delay_minutes} />
        </Field>
        <Button size="sm" variant="ghost" aria-label="Remove tier {i + 1}" onclick={() => (c.relTiers = c.relTiers.filter((_, j) => j !== i))}>remove</Button>
        <span class="pb-1.5 text-2xs text-muted">≈ {tierEtaMinutes(c.relTiers, i)} min after start</span>
      </div>
    {/each}
    <div class="mt-3 flex flex-wrap items-center gap-3">
      <Button
        size="sm"
        disabled={c.relTiers.length >= MAX_ROLLOUT_TIERS}
        onclick={() => { const last = c.relTiers[c.relTiers.length - 1]; c.relTiers = [...c.relTiers, { percent: Math.min(100, (last?.percent ?? 0) + 25), delay_minutes: 60 }]; }}>+ add tier</Button>
      <div class="grow"></div>
      <Button variant="ghost" onclick={() => (c.relFormOpen = false)}>Cancel</Button>
      <Button
        variant="primary"
        disabled={c.relBusy || !!c.relTierError || !c.relVersion.trim()}
        onclick={c.submitRelRollout}>Start rollout</Button>
    </div>
    {#if c.relTierError}
      <!-- Live validation of the tier list; it clears as the tiers are fixed. -->
      <Alert tone="danger" class="mt-2">{c.relTierError}</Alert>
    {/if}
    {#if c.relErr}
      <Alert tone="danger" class="mt-2" onDismiss={() => (c.relErr = "")}>{c.relErr}</Alert>
    {/if}
  </div>
{/if}

{#if c.rolloutRows.length}
  <div class="mt-4 rounded-panel border border-border p-4">
    <div class="flex flex-wrap items-center gap-3">
      <h3 class="font-medium">Rollouts in flight</h3>
      <span class="text-xs text-muted">
        promotion is evaluated on central's minute tick; coverage is by stable agent-id bucket
      </span>
    </div>
    <DataTable
      class="mt-2"
      caption="Rollouts in flight"
      captionHidden
      columns={[
        { key: "group", label: "Group", cell: rolloutGroupCell },
        { key: "target", label: "Target", cell: rolloutTargetCell },
        { key: "progress", label: "Progress", cell: rolloutProgressCell },
        { key: "covered", label: "Covered", cell: rolloutCoveredCell },
        { key: "next", label: "Next promotion", cell: rolloutNextCell },
        { key: "actions", label: "Actions", align: "right", cell: rolloutActionsCell },
      ]}
      rows={c.rolloutRows}
      rowKey={(row) => row.key} />
  </div>
{/if}

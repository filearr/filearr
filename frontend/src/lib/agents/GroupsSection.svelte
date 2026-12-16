<script lang="ts">
  import { Alert, Badge, Button, DataTable } from "../ui";
  import { describeRollout } from "../configGroups";
  import type { ConfigGroupOut } from "../api";
  import { agentsContext } from "./AgentsController.svelte";

  // Agents → Groups (P9 4b): the configuration-groups table. Its New group and
  // edit buttons open the group dialog, which the page shell owns (it outlives
  // a sub switch) and loads on first use.
  const c = agentsContext.get();
</script>

<!-- ---- configuration-groups table cells ------------------------------------- -->
{#snippet groupNameCell(g: ConfigGroupOut)}
  <span class="inline-flex flex-wrap items-center gap-1 font-medium">
    {g.name}
    {#if g.is_system}
      <span title="The permanent Global group: every agent is a member, its name and priority are fixed, and it cannot be deleted. Its document is the fleet-wide baseline."><Badge>system</Badge></span>
    {/if}
  </span>
{/snippet}

{#snippet groupPriorityCell(g: ConfigGroupOut)}
  <span class="inline-flex items-center gap-1 whitespace-nowrap tabular-nums text-muted">
    {g.priority}
    {#if !g.is_system}
      <!-- One reorder request with the whole order (see reorderGroup); the
           priorities stay numbers an operator can also type into the dialog. -->
      <Button
        size="sm"
        variant="ghost"
        aria-label="Apply {g.name} earlier"
        disabled={c.reordering || c.reorderable[0]?.id === g.id}
        title="Apply this group EARLIER (lower priority), so groups below it can override it."
        onclick={() => c.reorderGroup(g, -1)}><span aria-hidden="true">↑</span></Button>
      <Button
        size="sm"
        variant="ghost"
        aria-label="Apply {g.name} later"
        disabled={c.reordering || c.reorderable[c.reorderable.length - 1]?.id === g.id}
        title="Apply this group LATER (higher priority), so it overrides the groups above it."
        onclick={() => c.reorderGroup(g, 1)}><span aria-hidden="true">↓</span></Button>
    {/if}
  </span>
  {#if c.reorderErr[g.id]}
    <Alert tone="danger" class="mt-1" onDismiss={() => (c.reorderErr[g.id] = "")}>{c.reorderErr[g.id]}</Alert>
  {/if}
{/snippet}

{#snippet groupMembersCell(g: ConfigGroupOut)}
  <span
    class="tabular-nums text-muted"
    title={g.is_system ? "Every enrolled agent — membership in Global is implicit." : "Agents explicitly added to this group."}>{g.member_count}</span>
{/snippet}

{#snippet groupVersionCell(g: ConfigGroupOut)}
  <span class="tabular-nums text-muted">v{g.current_version}</span>
{/snippet}

{#snippet groupRolloutCell(g: ConfigGroupOut)}
  {#if g.active_rollout}
    <span title={`Version ${g.active_rollout.target_version} is being delivered in ${g.active_rollout.tiers.length} tier(s). Manage it on the Rollouts tab.`}>
      <Badge tone="info">→ v{g.active_rollout.target_version} · {describeRollout(g.active_rollout)}</Badge>
    </span>
  {:else}
    <span class="text-muted">—</span>
  {/if}
{/snippet}

{#snippet groupDescriptionCell(g: ConfigGroupOut)}
  <span class="block max-w-[18rem] truncate text-muted" title={g.description ?? ""}>{g.description ?? "—"}</span>
{/snippet}

{#snippet groupActionsCell(g: ConfigGroupOut)}
  <div class="flex flex-wrap justify-end gap-1">
    <Button size="sm" onclick={() => c.openEdit(g)}>edit</Button>
    {#if !g.is_system}
      <Button size="sm" variant="danger" onclick={() => c.removeGroup(g)}>delete</Button>
    {/if}
  </div>
  {#if c.groupErr[g.id]}
    <Alert tone="danger" class="mt-1 text-left" onDismiss={() => (c.groupErr[g.id] = "")}>{c.groupErr[g.id]}</Alert>
  {/if}
{/snippet}

<!-- Configuration groups -->
<div class="mt-4">
  <div class="flex items-center gap-3">
    <h3 class="font-medium">Configuration groups</h3>
    <span class="text-xs text-muted">layered per key, lowest priority first</span>
    <div class="grow"></div>
    <Button variant="primary" onclick={c.openCreate}>New group</Button>
  </div>
  <p class="mt-1 text-xs text-muted">
    Rows are listed in <b>merge order</b>: each group applies over the ones
    above it and wins only the keys it actually sets. <b>Global</b> is
    permanent, contains every agent and always applies first, so it is the
    fleet-wide baseline. Use the arrows to change a group's priority, and
    <b>edit</b> to change its settings, its policy keys, or to publish a change
    as a phased rollout.
  </p>

  <!-- Height held for the rows (CLS): `reserve` keeps the legend below out
       of view on phones until the cards arrive; from md a floor on the table
       while it loads. -->
  <DataTable
    class="mt-2 {c.partLoaded("groups") ? '' : 'md:min-h-44 lg:min-h-32'}"
    reserve="min-h-[32rem] md:min-h-0"
    caption="Configuration groups"
    captionHidden
    columns={[
      { key: "name", label: "Name", cell: groupNameCell },
      { key: "priority", label: "Priority", cell: groupPriorityCell },
      { key: "member_count", label: "Members", cell: groupMembersCell },
      { key: "current_version", label: "Version", cell: groupVersionCell },
      { key: "rollout", label: "Rollout", cell: groupRolloutCell },
      { key: "description", label: "Description", cell: groupDescriptionCell },
      { key: "actions", label: "Actions", align: "right", cell: groupActionsCell },
    ]}
    rows={c.groups}
    rowKey={(g) => g.id}
    loading={!c.partLoaded("groups")}
    emptyMessage="No configuration groups yet. Create one with New group." />
  <!-- Legends for the Priority and Version columns (formerly header tooltips). -->
  <dl class="mt-2 grid gap-1 text-xs text-muted sm:grid-cols-[auto_1fr] sm:gap-x-3">
    <dt class="font-medium text-fg">Priority</dt>
    <dd>Merge rank. Lower applies FIRST, so a higher number wins any key both groups set. Ties are legal and break deterministically by name.</dd>
    <dt class="font-medium text-fg">Version</dt>
    <dd>The version uncovered agents receive. A phased rollout delivers a NEWER version to part of the fleet without changing this number until it completes.</dd>
  </dl>
</div>

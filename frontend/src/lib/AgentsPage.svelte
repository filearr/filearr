<script lang="ts" module>
  // The configuration-group dialog's body and footer (~1,000 lines of form)
  // load as their own chunk on the dialog's first open. The import is started
  // once per app (as App.svelte's loadPage) and its settled module is kept, so
  // a later open — even after the page remounts — renders at once without
  // passing through the await's "Loading…" state. The Modal itself stays here,
  // so its open/close/dirty behaviour does not depend on the chunk.
  type GroupDialogModule = typeof import("./agents/GroupDialog.svelte");
  let groupDialogModule: Promise<GroupDialogModule> | undefined;
  // $state: the first load flips the {#if} below from the await's pending
  // state to the dialog.
  let groupDialogLoaded = $state<GroupDialogModule | undefined>();
  function loadGroupDialog(): Promise<GroupDialogModule> {
    return (groupDialogModule ??= import("./agents/GroupDialog.svelte").then((m) => (groupDialogLoaded = m)));
  }
</script>

<script lang="ts">
  import { onDestroy, untrack } from "svelte";
  import { allowedSubs } from "./access";
  import type { AuthPrincipal } from "./api";
  import { SUB_LABELS, isSubOf, subHash, type AgentsSub, type Sub } from "./routes";
  import { Alert, Button, Modal, StateBlock, SubNav } from "./ui";
  import { AgentsController, agentsContext } from "./agents/AgentsController.svelte";
  import FleetSection from "./agents/FleetSection.svelte";
  import EnrollSection from "./agents/EnrollSection.svelte";
  import GroupsSection from "./agents/GroupsSection.svelte";
  import RolloutsSection from "./agents/RolloutsSection.svelte";

  // W6-D4 — the agent management page: fleet status header, the agents table,
  // enrollment + console-installer card, and configuration-group CRUD.
  //
  // P13 (2026-08-11) collapsed the console's two competing groupings into ONE.
  // The page used to show two adjacent, differently-named group controls: one
  // selected a whole policy document by precedence walk (and doubled as the
  // release cohort for un-promoted builds), the other an orthogonal settings
  // bundle that policy resolution never consulted. Operators read the second and
  // got the first. Now there is a single kind of CONFIGURATION GROUP: an agent
  // belongs to the permanent Global group plus any number of others, they layer
  // per key in ascending priority (later wins), and every policy key is edited
  // inside the group dialog.
  //
  // The page shell (P9 4b). `sub` is the section App resolved from
  // `#/agents/<sub>` and access.ts allows (routes.ts SUBROUTES): Fleet (tiles,
  // registered agents), Enrollment, Groups and Rollouts, each in
  // ./agents/*Section.svelte. The header (title, Refresh, the load error) stays
  // above the SubNav on every sub. The section h2 (id="sub-heading") renders in
  // the same update as `sub` changes: App focuses it after one tick().
  let {
    me = null,
    authDisabled = false,
    sub = null,
  }: { me?: AuthPrincipal | null; authDisabled?: boolean; sub?: Sub | null } = $props();

  // App only passes an Agents sub; anything else renders no section.
  const shown = $derived<AgentsSub | null>(sub && isSubOf("agents", sub) ? (sub as AgentsSub) : null);

  // One state owner (P9 ruling 5): the AgentsController created here holds
  // every piece of page state and every action, the refresh gate, the 15 s
  // poller and the 15 s clock, and is provided through context to the
  // sections and the group dialog. Its first `show()` starts the first load
  // and the poller; a later sub switch loads the newly visible sub's parts.
  const uid = $props.id();
  const c = agentsContext.set(new AgentsController({ uid, sub: () => shown }));

  $effect(() => {
    const s = shown;
    untrack(() => c.show(s));
  });
  onDestroy(() => c.destroy());

  const navItems = $derived(
    allowedSubs("agents", me, authDisabled).map((s) => ({ value: s, label: SUB_LABELS[s], href: subHash("agents", s) })),
  );
</script>

<div class="mt-4">
  <div class="flex items-center gap-3">
    <h2 class="text-lg font-semibold">Agents</h2>
    <span class="text-xs text-muted">distributed fleet</span>
    <div class="grow"></div>
    <Button size="sm" onclick={c.refresh}>Refresh</Button>
  </div>

  <SubNav class="mt-4" label="Agents" current={shown ?? ""} items={navItems} />

  {#if shown}
    {@const st = c.section(shown)}
    <section class="mt-6" aria-labelledby="sub-heading">
      <h2 id="sub-heading" tabindex="-1" class="text-lg font-semibold outline-none">{SUB_LABELS[shown]}</h2>
      <!-- Per section (P10 ruling 15): a part this sub renders that never
           loaded and failed puts an error block with Retry in its place; one
           that loaded and failed later leaves an Alert over the last good
           copy. A failing part of another sub never holds this one. -->
      {#if !st.ready && st.error}
        <StateBlock state="error" message={st.error} onRetry={c.refresh} />
      {:else}
        {#if st.error}
          <Alert tone="danger" class="mt-3" onDismiss={() => c.dismissLoadError(shown)}>{st.error}</Alert>
        {/if}
        {#if shown === "fleet"}
          <FleetSection />
        {:else if shown === "enroll"}
          <EnrollSection />
        {:else if shown === "groups"}
          <GroupsSection />
        {:else if shown === "rollouts"}
          <RolloutsSection />
        {/if}
      {/if}
    </section>
  {/if}
</div>

<!-- Config-group create/edit dialog. State-driven: `dialog` holds the form.
     A successful save sets it to null, which closes without asking; every user
     dismissal (Escape, backdrop, ×, Cancel → close()) asks "Discard changes?"
     first while the form differs from what was opened. Here rather than in the
     Groups section, so it outlives a sub switch (e.g. the browser's Back). -->
<Modal open={!!c.dialog} onClose={() => (c.dialog = null)} dirty={c.dialogDirty} size="xl" title={c.dialogTitle}>
  {#snippet children({ close })}
    {#if groupDialogLoaded}
      <groupDialogLoaded.default part="body" {close} />
    {:else}
      {#await loadGroupDialog()}
        <StateBlock state="loading" message="Loading…" />
      {:catch}
        <!-- As App's page loader: a deploy replaced the chunk this tab references. -->
        <StateBlock
          state="error"
          message="This dialog failed to load — Filearr may have been updated since this tab was opened."
          onRetry={() => location.reload()} />
      {/await}
    {/if}
  {/snippet}
  {#snippet footer({ close })}
    {#if groupDialogLoaded}
      <groupDialogLoaded.default part="footer" {close} />
    {/if}
  {/snippet}
</Modal>

<script lang="ts">
  import { onMount } from "svelte";
  import { fmtDateTime } from "../format";
  import { Alert, Badge, Button, Checkbox, DataTable, Field, Input, Select, StateBlock, Textarea } from "../ui";
  import type { GroupForm, SelRow } from "../configGroupPayload";
  import ScheduleField from "../ScheduleField.svelte";
  import {
    POLICY_FIELDS,
    POLICY_SECTIONS,
    RESERVED_POLICY_KEYS,
    hasZoneSuffix,
    withZoneSuffix,
    type PolicyFieldSpec,
  } from "../agentPolicyDoc";
  import { MAX_ROLLOUT_TIERS, describeRollout, tierEtaMinutes } from "../configGroups";
  import { collectorStanding, preservedUnknownCollectors } from "../inventoryCollectors";
  import {
    AGENT_LOG_LEVELS,
    SCAN_PRESET_NAMES,
    MAX_RETAIN_SNAPSHOTS,
    type ConfigVersionOut,
  } from "../api";
  import { agentsContext } from "./AgentsController.svelte";

  // The configuration-group create/edit dialog's body and footer (P9 4b). The
  // page shell owns the Modal (open, close and the dirty check are unchanged)
  // and loads this module on the dialog's first open, as its own chunk: it is
  // ~1,000 lines of form that most visits never open. The shell renders it
  // twice — `part="body"` in the Modal's body and `part="footer"` in its
  // footer — and both read the one AgentsController.
  let { part, close }: { part: "body" | "footer"; close: () => void } = $props();

  const c = agentsContext.get();

  // First open only: the Modal's initial focus ran while this chunk was still
  // loading, so it landed on the panel's Close button (or the panel). Once the
  // body mounts, move it to the first control, as the Modal does on a later
  // open (its default: the panel's first focusable, in DOM order the body's
  // first control). On a later open the body mounts before that focus runs,
  // focus is still outside the dialog, and nothing is done here.
  const FOCUSABLE =
    'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
  onMount(() => {
    if (part !== "body") return;
    const panel = document.activeElement?.closest<HTMLElement>('[role="dialog"]');
    panel?.querySelector<HTMLElement>(FOCUSABLE)?.focus();
  });
  // Prefix for the few ids this dialog wires by hand (policy-field errors).
  const uid = $props.id();

  function fmt(iso: string | null): string {
    return iso ? fmtDateTime(iso) : "—";
  }
  const SETTINGS_SECTIONS: { id: string; label: string; blurb: string }[] = [
    {
      id: "delivery",
      label: "Log level (delivery settings)",
      blurb:
        "Agent-wide settings delivered under the document's `group` section. " +
        "Media-scan scheduling lives in the Scheduling section further down.",
    },
    {
      id: "surface",
      label: "Local access (settings)",
      blurb:
        "The per-group form of the three local-surface gates. A value set here " +
        "is LIFTED over the policy key of the same name in the delivered document.",
    },
    {
      id: "inventory",
      label: "Inventory & permission snapshots",
      blurb:
        "Which host-inventory collectors run, over which paths, and on what " +
        "schedule (central's clock). Separate from media-scan scheduling.",
    },
    {
      id: "selections",
      label: "Scan selections",
      blurb: "Per-OS presets and path specs the agent expands into scan roots.",
    },
  ];
  const sectionFields = (section: string): PolicyFieldSpec[] =>
    POLICY_FIELDS.filter((f) => f.section === section);

  /** Hover text for a policy field's label and control: the visible hint plus
   *  the key and the absent-key behaviour — the two things needed before
   *  deciding whether this group should set it at all. */
  const fieldTitle = (f: PolicyFieldSpec): string =>
    `${f.label} (${f.key}) — ${f.hint} Not set here → a lower-priority group supplies it, or ${f.fallback}.`;
  function emptySel(): SelRow {
    return { preset: "", pathsText: "", includeText: "", excludeText: "", enabled: true };
  }
  // 2026-08-23: friendly inventory scheduling. The cron is authored VERBATIM in
  // the clock the group picks (ScheduleField offsetMinutes=0) and central
  // evaluates it there: UTC by default, a named IANA zone (DST-aware), or each
  // agent's own local time (from its self-reported UTC offset).
  const browserZone = (() => {
    try {
      return Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    } catch {
      return "";
    }
  })();
  /** This browser's UTC offset (minutes east) at a zone-less ISO date-time —
   *  JS reads that form as local time, so DST on THAT date is honoured. */
  const browserOffsetAt = (iso: string): number => {
    // A space separator or a bare date would not read as LOCAL time in JS.
    let v = iso.trim().replace(" ", "T");
    if (/^\d{4}-\d{2}-\d{2}$/.test(v)) v += "T00:00";
    const t = new Date(v);
    return Number.isNaN(t.getTime()) ? -new Date().getTimezoneOffset() : -t.getTimezoneOffset();
  };
  const invTzLabel = (tz: string): string =>
    tz === "" ? "UTC" : tz === "agent" ? "each agent's local time" : tz;

  // Friendly presets for the policy's scan_interval_seconds; anything else is
  // "custom" and edited as raw seconds beside the select.
  const INTERVAL_PRESETS: { s: number; label: string }[] = [
    { s: 900, label: "every 15 minutes" },
    { s: 1800, label: "every 30 minutes" },
    { s: 3600, label: "hourly" },
    { s: 7200, label: "every 2 hours" },
    { s: 21600, label: "every 6 hours" },
    { s: 43200, label: "every 12 hours" },
    { s: 86400, label: "daily" },
  ];
  const intervalPresetValue = (raw: string): string =>
    INTERVAL_PRESETS.some((p) => String(p.s) === raw.trim()) ? raw.trim() : "custom";
</script>

<!-- ---- version-history table cells (group dialog) --------------------------- -->
{#snippet historyVersionCell(h: ConfigVersionOut)}
  <span class="inline-flex items-center gap-1 tabular-nums">
    v{h.version}
    {#if h.version === c.dialog?.currentVersion}<Badge tone="ok">current</Badge>{/if}
  </span>
{/snippet}

{#snippet historySeqCell(h: ConfigVersionOut)}
  <span class="tabular-nums text-muted">{h.seq}</span>
{/snippet}

{#snippet historyActorCell(h: ConfigVersionOut)}
  <span class="text-muted">{h.actor ?? "—"}</span>
{/snippet}

{#snippet historyNoteCell(h: ConfigVersionOut)}
  <span class="block max-w-[14rem] truncate text-muted" title={h.note ?? ""}>{h.note ?? "—"}</span>
{/snippet}

{#snippet historyWrittenCell(h: ConfigVersionOut)}
  <span class="text-muted">{fmt(h.created_at)}</span>
{/snippet}

{#snippet historyActionsCell(h: ConfigVersionOut)}
  <div class="flex flex-wrap justify-end gap-1">
    <Button
      size="sm"
      variant="ghost"
      aria-expanded={c.historyOpenSeq === h.seq}
      aria-controls={c.historyOpenSeq === h.seq ? c.historyJsonId(h.seq) : undefined}
      data-json-for={h.seq}
      onclick={() => c.toggleHistoryJson(h)}>
      {c.historyOpenSeq === h.seq ? "hide" : "view JSON"}
    </Button>
    {#if h.version !== c.dialog?.currentVersion}
      <Button
        size="sm"
        disabled={c.dialogBusy}
        title="Copy this snapshot forward as a new version and publish it immediately."
        onclick={() => c.restoreVersion(h)}>restore this version</Button>
    {/if}
  </div>
{/snippet}

<!-- A collapsible dialog section. Everything except General starts closed: the
     dialog now carries the whole group document (~40 fields across settings and
     policy) and an operator almost always came to change exactly one thing.
     A bespoke disclosure header (not a Button): full-width, two-line. -->
{#snippet sectionHead(id: string, label: string, blurb: string)}
  <button
    type="button"
    class="flex w-full items-baseline gap-2 rounded-control border border-border px-3 py-2 text-left hover:bg-surface-3"
    aria-expanded={!!c.openSections[id]}
    onclick={() => c.toggleSection(id)}>
    <span class="text-muted" aria-hidden="true">{c.openSections[id] ? "▾" : "▸"}</span>
    <span class="text-sm font-medium">{label}</span>
    <span class="text-xs text-muted">{blurb}</span>
  </button>
{/snippet}

{#if c.dialog}
  {#if part === "body"}
    {@render groupDialogBody(c.dialog)}
  {:else}
    {#if c.dialogError}
      <!-- Save, publish and restore errors: in the footer beside the buttons
           that raised them, which stay in view while the body scrolls. -->
      <Alert tone="danger" class="w-full" onDismiss={() => (c.dialogError = "")}>{c.dialogError}</Alert>
    {/if}
    {#if c.dialogConflict?.kind === "version"}
      <Alert tone="warn" class="w-full" onDismiss={() => (c.dialogConflict = null)}>
        <span class="inline-flex flex-wrap items-center gap-2">
          Changed by someone else{c.dialogConflict.latest !== null ? ` (now v${c.dialogConflict.latest})` : ""} — reload to see it; nothing was saved.
          <Button size="sm" disabled={c.dialogBusy} onclick={c.reloadDialogGroup}>Reload</Button>
        </span>
      </Alert>
    {:else if c.dialogConflict?.kind === "rollout"}
      <Alert tone="warn" class="w-full" onDismiss={() => (c.dialogConflict = null)}>
        <span class="inline-flex flex-wrap items-center gap-2">
          A rollout of version {c.dialogConflict.targetVersion ?? "?"} is {c.dialogConflict.status} for this group, so nothing was published.
          <Button size="sm" variant="danger" disabled={c.dialogBusy} onclick={() => c.supersedeAndPublish(c.conflictMode)}>Cancel rollout and publish</Button>
        </span>
      </Alert>
    {/if}
    {#if !c.historyView}{@render groupDialogFooter(c.dialog, close)}{/if}
  {/if}
{/if}

{#snippet groupDialogBody(d: GroupForm)}
  {#if d.id !== null}
    <div class="mb-3 flex flex-wrap items-center gap-2">
      <span
        class="text-xs text-muted"
        title="The version uncovered members receive today. Every publish writes a NEW version — nothing is ever rewritten in place.">
        v{d.currentVersion}{d.latestVersion > d.currentVersion ? ` (v${d.latestVersion} published)` : ""} · {d.memberCount} member{d.memberCount === 1 ? "" : "s"}
      </span>
      {#if !c.historyView}
        <Button
          size="sm"
          variant="ghost"
          title="Past versions of this group's document, newest first — with a one-click restore that republishes an old snapshot as a new version."
          onclick={c.openHistory}>history</Button>
      {/if}
    </div>
  {/if}

  {#if c.dialogRollout}
    <Alert tone="warn" live={false} class="mb-3 text-xs">
      <b>A rollout of version {c.dialogRollout.target_version} is live</b>
      ({describeRollout(c.dialogRollout)}). A new version cannot be published
      beside it: Save is refused, then offers to cancel the rollout and publish
      (the agents it already covered fall back with everyone else). Name,
      description and priority edits are not blocked. To let it finish, manage
      it in the rollouts card.
    </Alert>
  {/if}

  {#if c.historyView}
    <!-- In-dialog history view. Deliberately a VIEW rather than a second
         modal: restoring re-seeds the form behind it, so stacking two
         dialogs would hide the thing that just changed. -->
    <div>
      <Button size="sm" variant="ghost" onclick={() => (c.historyView = false)}>← back to editing</Button>
      <DataTable
          class="mt-2"
          caption="Version history of {d.name}"
          captionHidden
          columns={[
            { key: "version", label: "Version", cell: historyVersionCell },
            { key: "seq", label: "Generation", cell: historySeqCell },
            { key: "actor", label: "Actor", cell: historyActorCell },
            { key: "note", label: "Note", cell: historyNoteCell },
            { key: "created_at", label: "Written", cell: historyWrittenCell },
            { key: "actions", label: "Actions", align: "right", cell: historyActionsCell },
          ]}
          rows={c.historyRows}
          rowKey={(h) => h.seq}
          loading={c.historyLoading}
          error={c.historyError ? `Could not load the history: ${c.historyError}` : null}
          onRetry={c.openHistory}
          emptyMessage="No versions recorded for this group. Save a change to start its history." />
      {#if c.historyRows.length}
        <p class="mt-2 text-xs text-muted">
          <b>Generation</b> is the fleet-wide generation counter a snapshot advanced —
          the number an agent echoes back as its applied generation.
        </p>
      {/if}
      {#each c.historyRows as h (h.seq)}
        {#if c.historyOpenSeq === h.seq}
          <section id={c.historyJsonId(h.seq)} aria-labelledby="{c.historyJsonId(h.seq)}-heading" class="mt-2">
            <div class="flex items-center gap-2">
              <h4 id="{c.historyJsonId(h.seq)}-heading" tabindex="-1" class="text-xs font-semibold">Version {h.version} — settings and policy</h4>
              <span class="grow"></span>
              <Button size="sm" variant="ghost" onclick={() => c.hideHistoryJson(h)}>Hide</Button>
            </div>
            <pre class="mt-1 max-h-72 overflow-auto rounded-control bg-surface-3 p-2 font-mono text-2xs text-fg">{JSON.stringify(
                { settings: h.settings, policy: h.policy },
                null,
                2,
              )}</pre>
          </section>
        {/if}
      {/each}
    </div>
  {:else}
    <div class="flex flex-col gap-3">
      <!-- General: the only section open on entry. -->
      {@render sectionHead("general", "General", "Name, description and merge priority.")}
      {#if c.openSections.general}
        <div class="flex flex-col gap-3 rounded-control border border-border p-3">
          {#if d.isSystem}
            <Alert tone="info" live={false} class="text-xs">
              This is the permanent <b>Global</b> group. Every agent is a member, it
              always applies first, and its name and priority are fixed — every
              other group layers on top of what you set here. Its document is the
              only sensible place for a fleet-wide default.
            </Alert>
          {/if}
          <Field label="Name">
            <Input
              title="How this group is identified everywhere in this console and in enrollment tokens. Unique across the fleet — a duplicate is rejected — and 1–128 characters. Renaming keeps every member assigned."
              disabled={d.isSystem}
              bind:value={d.name} />
          </Field>
          <Field label="Description">
            <Input
              title="Free-text note for other operators, up to 1024 characters. Never sent to the agent."
              bind:value={d.description} />
          </Field>
          <Field label="Priority" hint="Lower applies first; a higher number wins the keys it sets." class="w-64">
            <Input
              type="number"
              min="0"
              max="1000000"
              title="Merge rank, 0–1000000. Groups apply in ASCENDING priority and the last one to set a key wins it, so a HIGHER number means this group overrides the others. Ties are legal and break deterministically by name. Global is pinned at 0."
              disabled={d.isSystem}
              bind:value={d.priority} />
          </Field>
        </div>
      {/if}

      <!-- 2026-08-23: three schedules exist in this document and operators
           could not tell them apart (user report). One glance-table up top
           says what each one does, who runs it and on whose clock. -->
      <Alert tone="info" live={false} class="text-xs" title="Where schedules live in this group">
        <ul class="mt-1 list-disc space-y-0.5 pl-4">
          <li><span class="font-medium">Media scans</span> (the agent scanning its own roots) —
            <span class="font-medium">Scheduling (media scans)</span> section below, policy key <code class="font-mono">scan_cron</code> / <code class="font-mono">scan_interval_seconds</code>.
            Runs on the agent, on the agent's local clock.</li>
          <li><span class="font-medium">Host inventory &amp; permission snapshots</span> —
            <span class="font-medium">Inventory &amp; permission snapshots</span> section, <code class="font-mono">inventory.schedule_cron</code>.
            Central enqueues the run on each occurrence (time zone of your choice), the agent executes it; the per-agent <em>inventory</em> action fires the same run now.</li>
          <li>Scans of libraries mounted on central itself are scheduled on the Libraries page, not here.</li>
        </ul>
      </Alert>

      {@render sectionHead("delivery", SETTINGS_SECTIONS[0].label, SETTINGS_SECTIONS[0].blurb)}
      {#if c.openSections.delivery}
        <div class="flex flex-wrap gap-4 rounded-control border border-border p-3">
          <Field
            label="Log level"
            hint="The agent live-retunes its log threshold from this on the next policy poll; unset keeps its local flag/env/sidecar level."
            class="w-64">
            <Select
              title="Log verbosity for this group's members. Agents ≥ 1.5.3 apply it on the next policy poll (it wins over the local default while set); (unset) omits the key and the local flag/env/sidecar resolution stands."
              bind:value={d.logLevel}>
              <option value="">(unset)</option>
              {#each AGENT_LOG_LEVELS as lvl}
                <option value={lvl}>{lvl}</option>
              {/each}
            </Select>
          </Field>
        </div>
      {/if}

      {@render sectionHead("surface", SETTINGS_SECTIONS[1].label, SETTINGS_SECTIONS[1].blurb)}
      {#if c.openSections.surface}
        <div class="rounded-control border border-border p-3">
          <p class="text-xs text-muted">
            Inherit = this group says nothing, so a lower-priority group or the
            agent's built-in default supplies the value. These three exist in
            BOTH halves of the document: a non-null value here is lifted over the
            policy key of the same name in the Local access policy section below,
            for this group's layer only.
          </p>
          <div class="mt-2 flex flex-wrap gap-4">
            <Field label="Web UI" class="w-48">
              <Select
                title="Read-only browser search served by the agent itself, on loopback 127.0.0.1:8686 by default. Off by default for an agent central has never reached. Fails closed when the agent's cached policy goes stale past its offline-grace window. This gates what is SERVED; the listener address is a host setting (FILEARR_AGENT_WEBUI_ADDR / _WEBUI_ALLOW_REMOTE)."
                bind:value={d.webUI}>
                <option value="">Inherit</option>
                <option value="on">On</option>
                <option value="off">Off</option>
              </Select>
            </Field>
            <Field label="Web UI auth token" class="w-48">
              <Select
                title="Whether the local web UI demands the agent's bootstrap token before serving anything. Required is the default for an agent central has never reached. Never affects the CLI, which authenticates by peer credentials instead."
                bind:value={d.authRequired}>
                <option value="">Inherit</option>
                <option value="on">Required</option>
                <option value="off">Not required</option>
              </Select>
            </Field>
            <Field label="Local query API / CLI" class="w-48">
              <Select
                title="The on-device `filearr query` socket — offline local search from the agent host's own shell. On by default. Unlike the web UI it keeps answering through a long disconnection; an explicit Off persists through offline periods too, because the policy is cached on the agent."
                bind:value={d.localAccess}>
                <option value="">Inherit</option>
                <option value="on">On</option>
                <option value="off">Off</option>
              </Select>
            </Field>
          </div>
        </div>
      {/if}

      {@render sectionHead("inventory", SETTINGS_SECTIONS[2].label, SETTINGS_SECTIONS[2].blurb)}
      {#if c.openSections.inventory}
        <div class="rounded-control border border-border p-3">
          <div class="flex flex-wrap items-center gap-2">
            <Checkbox
              label="Inventory collection enabled"
              title="Master switch for scheduled host inventory collection on this group's members. With a schedule below, central enqueues the inventory command (the collectors ticked here over the paths/preset below) on each cron occurrence — the same run the per-agent Inventory button fires."
              bind:checked={d.inventoryEnabled} />
            <span title="With a schedule set, central enqueues inventory commands for this group's members on each occurrence — collectors, results, permission snapshots and the drift alert all ride the existing pipeline.">
              <Badge tone="ok">scheduled by central</Badge>
            </span>
          </div>
          <Checkbox
            class="mt-2"
            size="sm"
            label="Write the inventory block in this group"
            description={c.invForced
              ? "written: a field below is set"
              : d.invWrite
                ? "written even with everything off — switches inventory OFF for members a lower-priority group turns it on for"
                : "not written: this group says nothing about inventory, so a lower-priority group decides"}
            title="An inventory block overrides the inventory block of every lower-priority group for shared members, even one with inventory off. That is how a group switches inventory off. Set any field below and the block is written anyway; tick this to write it with everything at its default."
            disabled={c.invForced}
            checked={d.invWrite || c.invForced}
            onchange={(e) => (d.invWrite = e.currentTarget.checked)} />
          <!-- Collectors. The master switch above gates whether ANY of this runs,
               so the block dims (the page-family idiom — cf. AlertsPage's
               hash-only checkbox) and says so. It is deliberately NOT hard-
               disabled: this dialog's whole posture is that configuration can be
               authored inert and switched on later ("unticking keeps it authored
               but inert" on scan selections), and locking the list behind the
               master switch would force a fleet-visible toggle just to edit it. -->
          <div class="mt-3" class:opacity-50={!d.inventoryEnabled}>
            <div class="flex flex-wrap items-baseline gap-2">
              <span class="text-xs font-medium text-muted"
                title="Which inventory collectors this group's members should run. The list below is a CATALOGUE, not a whitelist: it is the union of the collectors this Filearr release can describe and every collector name your enrolled agents advertise. Central deliberately does not hard-code the vocabulary, so a newer agent build's collector still works — use 'add another' for a name nothing here knows yet. Max 64.">Collectors</span>
              {#if !d.inventoryEnabled}
                <span class="text-2xs text-muted"
                  title="Inventory collection is switched off for this group, so nothing below runs. The selection is still saved — author it now and tick the master switch when you want it live.">inventory collection is off — this selection is saved but inert</span>
              {/if}
            </div>

            {#if c.collectorEditor.mode === "loading"}
              <div title="Fetching GET /agents/inventory-collectors — the shipped catalogue plus every collector your enrolled agents advertise. Only requested when this dialog opens, because it is admin-only and costs a query over the agents table.">
                <StateBlock state="loading" compact message="Loading the collector catalogue…" />
              </div>
            {:else if c.collectorEditor.mode === "list"}
              <div class="mt-1 flex flex-col gap-1.5">
                {#each c.collectorEditor.choices as col (col.name)}
                  {@const st = collectorStanding(col)}
                  <!-- Raw <label> + checkbox, not Checkbox: the label carries
                       markup (the collector's id, a standing chip, platforms). -->
                  <label class="flex items-start gap-2 rounded-control border border-border p-2" title={st.note}>
                    <input type="checkbox" class="mt-1 size-4 shrink-0 accent-accent" checked={col.checked}
                      onchange={(e) => c.setCollector(col.name, e.currentTarget.checked)} />
                    <span class="min-w-0">
                      <span class="flex flex-wrap items-center gap-1.5">
                        <span class="text-sm text-fg">{col.label}</span>
                        <code class="font-mono text-2xs text-muted">{col.name}</code>
                        {#if st.kind === "active"}
                          <Badge>{col.advertisedBy} agent{col.advertisedBy === 1 ? "" : "s"}</Badge>
                        {:else if st.kind === "unmatched"}
                          <!-- Amber, not disabled: "nothing in your fleet reports
                               this" is a warning, never a prohibition — the host
                               that supports it may enroll tomorrow. -->
                          <Badge tone="warn">{st.chip}</Badge>
                        {:else}
                          <Badge tone="info">{st.chip}</Badge>
                        {/if}
                      </span>
                      <span class="mt-0.5 block text-xs text-muted">{col.description}</span>
                      {#if col.described}
                        <span class="mt-0.5 block text-2xs text-muted">{col.platforms.length ? col.platforms.join(" · ") : "platform not recorded"} — cost: {col.cost}</span>
                      {/if}
                    </span>
                  </label>
                {/each}
              </div>

              {#if preservedUnknownCollectors(c.collectorEditor).length}
                <p class="mt-1.5 text-2xs text-info"
                  title="These names are stored on this group but are neither described by this Filearr release nor advertised by any enrolled agent. They are kept exactly as stored and re-sent on save — dropping them would silently discard configuration. Untick one to actually remove it.">
                  Kept from this group's saved settings, unrecognised here:
                  <code class="font-mono">{preservedUnknownCollectors(c.collectorEditor).join(", ")}</code>
                </p>
              {/if}

              <!-- Escape hatch: the checkbox list must not be a cage. Naming a
                   collector for an agent build that has not rolled out yet is a
                   legitimate thing to want, and central stores free strings. -->
              <div class="mt-2 flex flex-wrap items-end gap-2">
                <Field label="Add another collector" error={c.collectorAddError || undefined} class="w-56">
                  <Input
                    size="sm"
                    class="font-mono"
                    title="Add a collector name that is neither in this release's catalogue nor advertised by any enrolled agent — for example when pre-configuring a group for an agent build you have not rolled out yet. Stored verbatim; an agent that does not implement it simply ignores it. Max 128 characters."
                    placeholder="other-collector"
                    bind:value={c.collectorAdd}
                    onkeydown={(e) => { if (e.key === "Enter") { e.preventDefault(); c.addCollector(); } }} />
                </Field>
                <Button
                  size="sm"
                  title="Add the typed name to the list as a ticked, unrecognised collector. Central never validates the vocabulary, so this always works; the name only does something on an agent build that implements it."
                  onclick={c.addCollector}>+ add another</Button>
              </div>
            {:else}
              <!-- Catalogue fetch failed. Falling back to the free-text field is
                   the honest degradation: an empty checkbox list would read as
                   "no collectors exist" and invite saving an emptied group. -->
              <Alert tone="warn" class="mt-1 text-xs">
                Could not load the collector list ({c.collectorEditor.reason}) — editing
                as text instead. Known names: <code class="font-mono">stat</code>,
                <code class="font-mono">owner</code>, <code class="font-mono">perms</code>,
                <code class="font-mono">placeholder</code>, plus anything a newer agent
                build implements. Nothing has been dropped. Your stored collectors are
                unchanged and still editable as text below; reopen the dialog to retry.
              </Alert>
              <Field label="Collectors (comma or newline separated)" class="mt-1">
                <Input
                  title="Which inventory collectors to run, by name, comma or newline separated. Central deliberately does not hard-code the vocabulary — a name no agent implements is ignored, not rejected. Max 64 names. Naming `permissions` here is one of the two things the permissions block below needs."
                  placeholder="stat, owner, perms"
                  bind:value={d.collectorsText} />
              </Field>
            {/if}

            <!-- 2026-08-23: scheduled collection. ALWAYS rendered — it used to
                 hide inside the catalogue-failed fallback above, so most
                 operators never discovered a schedule existed. Authored with
                 the friendly builder; the cron is stored VERBATIM in the clock
                 picked below and central evaluates it there (DST-aware for
                 named zones). -->
            <div class="mt-3 rounded-control border border-border p-2.5">
              <div class="flex flex-wrap items-baseline gap-2">
                <span class="text-xs font-medium text-muted"
                  title="When a schedule is set, central enqueues an inventory command for every member agent on each occurrence — the same run the per-agent Inventory button fires, so collectors, results and permission snapshots all ride the existing pipeline. An unfinished scheduled run suppresses the next occurrence.">Scheduled collection</span>
                <span class="text-2xs text-muted"
                  title="Without a schedule nothing collects on its own — inventory runs only when you press an agent's Inventory button.">Off = manual runs only (the per-agent Inventory button)</span>
              </div>
              <div class="mt-2">
                <ScheduleField value={d.invScheduleCron || null} offsetMinutes={0}
                  tzLabel={invTzLabel(d.invScheduleTz)} dstNote={false}
                  onChange={(cron) => { if (c.dialog) c.dialog.invScheduleCron = cron ?? ""; }} />
              </div>
              <div class="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
                <Field label="Time zone">
                  <Select
                    title="Which clock the schedule's times mean. UTC is the stored-document default. A named timezone is evaluated DST-aware by central, so an 04:00 schedule stays 04:00 wall-clock year-round. Each agent's local time uses the UTC offset agents self-report on every poll — one group can then run every host at its own 04:00."
                    bind:value={d.invScheduleTz}>
                    <option value="">UTC (server default)</option>
                    {#if browserZone && browserZone !== "agent"}
                      <option value={browserZone}>Console time — {browserZone}</option>
                    {/if}
                    <option value="agent">Each agent's local time</option>
                    {#if d.invScheduleTz && d.invScheduleTz !== "agent" && d.invScheduleTz !== browserZone}
                      <!-- a stored zone authored from another console keeps its
                           exact value selectable instead of being coerced -->
                      <option value={d.invScheduleTz}>{d.invScheduleTz}</option>
                    {/if}
                  </Select>
                </Field>
                <Field label="Preset (optional)">
                  <Input
                    title="Optional path-selection preset the scheduled run walks (e.g. user-documents). Combined with the explicit paths."
                    placeholder="user-documents"
                    bind:value={d.invPreset} />
                </Field>
              </div>
              {#if d.invScheduleTz === "agent"}
                <p class="mt-1 text-2xs text-muted"
                  title="Agents advertise their current UTC offset on every command poll, so a DST change reaches central within one poll interval. A build that predates the advertisement is scheduled on UTC until it upgrades.">
                  Uses the UTC offset each agent reports; an agent that has not reported one yet runs on UTC.
                </p>
              {/if}
              <div class="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
                <Checkbox
                  size="sm"
                  label="Inherit the scan paths"
                  description="agent's library roots + this group's scan selections"
                  title="Also walk what the agent scans: its library roots (as central knows them) plus the explicit paths of this group's enabled scan selections. Combined with any paths listed below. With no paths and no preset the run walks the scan roots anyway — ticking this makes that explicit and lets you add extra paths on top."
                  bind:checked={d.invInheritScanPaths} />
                <Field label="Max entries per run">
                  <Input
                    type="number"
                    min="1000"
                    max="5000000"
                    step="1000"
                    title="Maximum entries one run collects before the agent stops walking (the summary then says entries_capped). The agent default is 100,000 — a drive with more files than that is silently truncated unless this is raised. 1,000 – 5,000,000."
                    placeholder="100000 (agent default)"
                    bind:value={d.invMaxEntries} />
                </Field>
              </div>
              <Field label="Paths (one per line; blank = the agent's scan roots)" class="mt-2">
                <Textarea
                  class="font-mono"
                  rows={2}
                  title="Extra path specs the run walks, one per line (the agent's grammar: absolute paths like D:\ or /srv/share, or home_glob:* forms). Blank with no preset and the box above unticked still walks the agent's scan roots."
                  placeholder={"D:\\\nhome_glob:*"}
                  bind:value={d.invPathsText} />
              </Field>
            </div>
          </div>

          <!-- W7 permissions collector (advanced, collapsed by default) -->
          <Button
            size="sm"
            variant="ghost"
            class="mt-3"
            aria-expanded={c.advancedOpen}
            onclick={() => (c.advancedOpen = !c.advancedOpen)}>
            <span aria-hidden="true">{c.advancedOpen ? "▾" : "▸"}</span> Advanced: permissions collector
            {d.permsConfigured ? "(configured)" : "(not configured)"}
          </Button>
          {#if c.advancedOpen}
            <div class="mt-2 rounded-control border border-border p-3">
              <p class="text-xs text-muted">
                Detailed knobs for the <code class="font-mono">permissions</code>
                collector. Only takes effect when <code class="font-mono">permissions</code>
                is <em>also</em> named in Collectors above — an admin must both name
                the collector and configure it. It has no checkbox of its own unless
                an agent advertises it; use <em>+ add another</em> to name it.
              </p>
              <Checkbox
                class="mt-2"
                label="Include a permissions block in this group's settings"
                title="Whether a permissions object is written into this group's settings at all. Unticked omits the whole block, which keeps 'never configured' distinguishable from 'configured, everything off'."
                bind:checked={d.permsConfigured} />
              {#if d.permsConfigured}
                <div class="mt-2 flex flex-col gap-1.5">
                  <Checkbox
                    label="Enabled"
                    title="Runs the permissions collector. Off by default — the block can be authored and staged before it is switched on."
                    bind:checked={d.permsEnabled} />
                  <Checkbox
                    label="Resolve principal names"
                    description="best-effort SID/uid → display name"
                    title="Look each principal's display name up on the agent host. Best-effort: an unresolvable SID/uid is reported as-is rather than failing the collection. Costs a directory lookup per distinct principal."
                    bind:checked={d.permsResolveNames} />
                  <Checkbox
                    label="Include inherited ACEs"
                    description="off = explicit grants only"
                    title="Report ACEs a path inherited from its parents as well as those set directly on it. Off keeps the report to explicit grants, which is what makes a first run readable; on produces a much larger report."
                    bind:checked={d.permsIncludeInherited} />
                  <Checkbox
                    label="Exclude well-known principals"
                    description="SYSTEM, Administrators, root, Everyone, CREATOR OWNER"
                    title="Drop the baseline principals that appear on almost every path, so what is left is the grant someone actually made. On by default. Turn it off only when you are auditing the baseline itself."
                    bind:checked={d.permsExcludeWellKnown} />
                  <Checkbox
                    label="Collect share-level ACLs"
                    description="Windows only"
                    title="Also read the SMB share's own ACL, not just the filesystem's. Windows hosts only — a Linux or macOS agent has nothing to report here and skips it."
                    bind:checked={d.permsCollectShareAcls} />
                  <Checkbox
                    label="Include effective access"
                    description="reserved v2 — central accepts and stores it; the agent no-ops on it until the feature ships"
                    title="Resolve each principal's net effective access rather than listing raw ACEs. Reserved for v2: central accepts and stores the flag, and the agent no-ops on it until the feature ships."
                    bind:checked={d.permsIncludeEffective} />
                </div>
                <Field label="Exclude principals (comma or newline separated canonical ids; max 64)" class="mt-2">
                  <Input
                    size="sm"
                    class="font-mono"
                    title="Extra principals to drop from the report on top of the well-known list — typically backup and monitoring service accounts that hold access everywhere and drown out real findings. Canonical ids (a SID, or DOMAIN\user), max 64 entries of 128 characters."
                    placeholder="S-1-5-18, DOMAIN\\svc_backup"
                    bind:value={d.permsExcludePrincipalsText} />
                </Field>

                <div class="mt-3 rounded-control border border-border p-3">
                  <Checkbox
                    label="Include a change-audit block"
                    description="Snapshot-diff + alert routing for watched paths. Stored ahead of the collector; nothing consumes it yet."
                    title="Whether an audit object is written into the permissions block at all. Unticked omits it entirely."
                    bind:checked={d.auditConfigured} />
                  {#if d.auditConfigured}
                    <div class="mt-2 flex flex-wrap items-end gap-4">
                      <Checkbox
                        label="Enabled"
                        title="Take a permissions snapshot of the watch paths on each collection and diff it against the previous one. Off by default."
                        bind:checked={d.auditEnabled} />
                      <Checkbox
                        label="Alert on change"
                        title="Raise an alert when a diff is non-empty. Off means the snapshots are still taken and kept, just silently — useful while you learn what a normal week of churn looks like."
                        bind:checked={d.auditAlertOnChange} />
                      <Field label="Retain snapshots (1–{MAX_RETAIN_SNAPSHOTS})" class="w-48">
                        <Input
                          type="number"
                          min="1"
                          max={MAX_RETAIN_SNAPSHOTS}
                          title="How many past snapshots to keep per watch path before the oldest is discarded. Bounds the disk this costs on the agent; more snapshots means a longer diff history to look back through. Default 10."
                          bind:value={d.auditRetain} />
                      </Field>
                    </div>
                    <Field label="Watch paths (one per line; max 200 — path specs, syntax-checked only)" class="mt-2">
                      <Textarea
                        size="sm"
                        class="font-mono"
                        rows={2}
                        title="Which paths get snapshotted, one per line. Path specs — environment tokens (%USERPROFILE%, $HOME, ~) and globs are expanded ON THE AGENT, so a spec may resolve differently on each host and central cannot preview the result. Central only syntax-checks them. Max 200."
                        bind:value={d.auditWatchPathsText} />
                    </Field>
                  {/if}
                </div>
              {/if}
            </div>
          {/if}
        </div>
      {/if}

      {@render sectionHead("selections", SETTINGS_SECTIONS[3].label, SETTINGS_SECTIONS[3].blurb)}
      {#if c.openSections.selections}
        <div class="rounded-control border border-border p-3">
          <div class="flex items-center gap-2">
            <span class="text-sm font-medium">Scan selections</span>
            <span title="Agents on this group derive their scan roots from these selections: every policy poll rewrites the agent's scan.json root list (its local roots editor is locked while a group manages roots). A bare Windows drive such as D: means the drive root. Agent build 2026-08-18 or newer.">
              <Badge tone="ok">drives scan roots</Badge>
            </span>
            <div class="grow"></div>
            <Button size="sm" onclick={() => c.dialog && (c.dialog.selections = [...c.dialog.selections, emptySel()])}>+ add selection</Button>
          </div>
          {#if d.selections.length === 0}
            <StateBlock state="empty" compact message="No selections — the agent falls back to its defaults. Add one to choose its scan roots." />
          {/if}
          {#each d.selections as sel, i (i)}
            <div class="mt-3 rounded-control border border-border p-3">
              <div class="flex flex-wrap items-end gap-3">
                <Field label="Preset" class="w-56">
                  <Select
                    size="sm"
                    title="A predefined, per-OS folder set the AGENT resolves to real locations — Windows known folders (OneDrive-redirect aware), Linux XDG user-dirs, macOS user folders — with system files, thumbnails and caches excluded. Presets are why one selection works across a mixed fleet. (none) means this selection is defined purely by the path specs below."
                    bind:value={sel.preset}>
                    <option value="">(none)</option>
                    {#each SCAN_PRESET_NAMES as p}
                      <option value={p}>{p}</option>
                    {/each}
                  </Select>
                </Field>
                <Checkbox
                  label="enabled"
                  title="Whether this selection counts. Unticking keeps it authored but inert, so a scaffold can be staged and switched on later instead of being deleted and retyped."
                  bind:checked={sel.enabled} />
                <div class="grow"></div>
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label="Remove selection {i + 1}"
                  onclick={() => c.dialog && (c.dialog.selections = c.dialog.selections.filter((_, j) => j !== i))}>remove</Button>
              </div>
              <Field label="Path specs (one per line — env tokens / globs allowed)" class="mt-2">
                <Textarea
                  size="sm"
                  class="font-mono"
                  rows={2}
                  title="Extra locations for this selection, one per line. Environment tokens (%USERPROFILE%, $HOME, ~) and multi-user globs (/home/*/documents) are expanded ON THE AGENT, never centrally — so one spec covers every member of a mixed fleet, and central cannot show you what it will resolve to. Max 200 specs, 4096 characters each."
                  placeholder={"%USERPROFILE%/Documents\n/home/*/documents"}
                  bind:value={sel.pathsText} />
              </Field>
              <div class="mt-2 grid grid-cols-1 gap-3 sm:grid-cols-2">
                <Field label="Include regex (one per line)">
                  <Textarea
                    size="sm"
                    class="font-mono"
                    rows={2}
                    title="Only paths matching one of these expressions are kept, one per line. Empty means no include filter at all — everything the specs resolved that the excludes do not drop. Central compiles them with Python's re as a typo gate only; the agent's RE2 engine is the authority, so an exotic construct can pass here and behave differently there. Max 200."
                    bind:value={sel.includeText} />
                </Field>
                <Field label="Exclude regex (one per line)">
                  <Textarea
                    size="sm"
                    class="font-mono"
                    rows={2}
                    title="Paths matching any of these are dropped, one per line, applied after the includes. Same typo-gate caveat: central syntax-checks with Python's re, the agent evaluates with RE2. Max 200."
                    bind:value={sel.excludeText} />
                </Field>
              </div>
            </div>
          {/each}
        </div>
      {/if}

      <!-- The POLICY half of the group document. Same catalogue the old
           standalone policy editor rendered (./agentPolicyDoc), now scoped to
           ONE group: every field is tri-state, and "Inherit (not set)" means
           this group contributes nothing for that key, so a lower-priority
           group — or the agent's built-in default — supplies it. The label,
           key and hint sit in the left column, so the controls are named with
           aria-label and point at their validation message. -->
      {#each POLICY_SECTIONS as section (section.id)}
        {@render sectionHead(`policy:${section.id}`, section.label, section.blurb)}
        {#if c.openSections[`policy:${section.id}`]}
          <div class="rounded-control border border-border p-3">
            {#each sectionFields(section.id) as f (f.key)}
              {@const errId = `${uid}-policy-${f.key}-error`}
              {@const fieldErr = c.policyErrors[f.key]}
              {@const described = fieldErr ? errId : undefined}
              <div class="mt-3 grid grid-cols-1 gap-2 border-t border-border pt-3 first:mt-0 first:border-t-0 first:pt-0 md:grid-cols-[18rem_1fr]">
                <div>
                  <div class="flex flex-wrap items-center gap-1.5">
                    <span class="text-sm" title={fieldTitle(f)}>{f.label}</span>
                    {#if f.enforcedBy === "central"}
                      <span title="Enforced by CENTRAL, not the agent: central applies this when the agent asks, so it takes effect for every agent build — including old ones.">
                        <Badge tone="info">central-enforced</Badge>
                      </span>
                    {/if}
                  </div>
                  <code class="text-2xs text-muted" title={fieldTitle(f)}>{f.key}</code>
                  <p class="mt-0.5 text-xs text-muted" title={fieldTitle(f)}>{f.hint}</p>
                </div>

                <div>
                  {#if f.kind === "bool"}
                    <div class="w-48">
                      <Select
                        size="sm"
                        aria-label={f.label}
                        aria-describedby={described}
                        invalid={!!fieldErr}
                        title={fieldTitle(f)}
                        value={c.boolMode(f.key)}
                        onchange={(e) => c.setBoolMode(f.key, e.currentTarget.value)}>
                        <option value="">Inherit (not set)</option>
                        <option value="true">On</option>
                        <option value="false">Off</option>
                      </Select>
                    </div>
                  {:else}
                    <Checkbox
                      size="sm"
                      label="set in this group"
                      description={f.label}
                      title="Write this key into THIS group's policy section. Unticked leaves it absent, which is not the same as off — the key is then supplied by a lower-priority group, or falls back to {f.fallback}."
                      checked={d.policyForm[f.key]?.set ?? false}
                      onchange={(e) => c.setExplicit(f.key, e.currentTarget.checked)} />
                    {#if d.policyForm[f.key]?.set}
                      {#if f.kind === "int" && f.key === "scan_interval_seconds"}
                        <div class="mt-1 flex flex-wrap items-center gap-2">
                          <div class="w-48">
                            <Select
                              size="sm"
                              aria-label="{f.label} — common intervals"
                              title="Common intervals; pick custom to type the seconds."
                              value={intervalPresetValue(d.policyForm[f.key].value)}
                              onchange={(e) => { if (e.currentTarget.value !== "custom") c.setPolicyValue(f.key, e.currentTarget.value); }}>
                              {#each INTERVAL_PRESETS as p (p.s)}
                                <option value={String(p.s)}>{p.label}</option>
                              {/each}
                              <option value="custom">custom…</option>
                            </Select>
                          </div>
                          <div class="w-32">
                            <Input
                              size="sm"
                              type="number"
                              min={f.min}
                              max={f.max}
                              aria-label="{f.label} (seconds)"
                              aria-describedby={described}
                              invalid={!!fieldErr}
                              title={fieldTitle(f)}
                              value={d.policyForm[f.key].value}
                              oninput={(e) => c.setPolicyValue(f.key, e.currentTarget.value)} />
                          </div>
                          <span class="text-xs text-muted">seconds</span>
                        </div>
                      {:else if f.kind === "int"}
                        <div class="mt-1 w-48">
                          <Input
                            size="sm"
                            type="number"
                            min={f.min}
                            max={f.max}
                            aria-label={f.label}
                            aria-describedby={described}
                            invalid={!!fieldErr}
                            title={fieldTitle(f)}
                            value={d.policyForm[f.key].value}
                            oninput={(e) => c.setPolicyValue(f.key, e.currentTarget.value)} />
                        </div>
                      {:else if f.kind === "cron"}
                        <div class="mt-1 max-w-xl">
                          <ScheduleField value={d.policyForm[f.key].value || null} offsetMinutes={0}
                            tzLabel="the agent's local time" dstNote={false}
                            onChange={(cron) => c.setPolicyValue(f.key, cron ?? "")} />
                          <p class="mt-1 text-2xs text-muted">Times are the agent's own local clock. Off leaves the key set-but-empty (a save error) — untick “set in this group” to inherit instead.</p>
                        </div>
                      {:else if f.kind === "text"}
                        <div class="mt-1 w-80 max-w-full">
                          <Input
                            size="sm"
                            class="font-mono"
                            aria-label={f.label}
                            aria-describedby={described}
                            invalid={!!fieldErr}
                            title={fieldTitle(f)}
                            placeholder={f.placeholder ?? ""}
                            value={d.policyForm[f.key].value}
                            oninput={(e) => c.setPolicyValue(f.key, e.currentTarget.value)} />
                        </div>
                        {#if f.key === "update_not_before" && !fieldErr && !c.policyWarns[f.key] && !hasZoneSuffix(d.policyForm[f.key].value)}
                          {@const zoned = withZoneSuffix(d.policyForm[f.key].value, browserOffsetAt(d.policyForm[f.key].value))}
                          <p class="mt-1 flex flex-wrap items-center gap-2 text-2xs text-muted">
                            No zone: central reads this in ITS local time zone, not yours.
                            <Button size="sm" variant="ghost"
                              title="Append this browser's UTC offset on that date, so the hold ends at the moment you meant wherever central runs."
                              onclick={() => c.setPolicyValue(f.key, zoned)}>use {zoned.slice(d.policyForm[f.key].value.trim().length)} (this browser)</Button>
                          </p>
                        {/if}
                      {:else if f.kind === "presets"}
                        <!-- Toggle chips (aria-pressed): a bespoke segment-style
                             control, kept raw with token classes. -->
                        <div class="mt-1 flex flex-wrap gap-1">
                          {#each c.presetNames as p (p)}
                            {@const chosen = d.policyForm[f.key].value
                              .split(/[\n,]/)
                              .map((x) => x.trim())
                              .includes(p)}
                            <button type="button"
                              aria-pressed={chosen}
                              class="rounded-full border px-2 py-0.5 text-2xs {chosen
                                ? 'border-transparent bg-accent text-accent-fg'
                                : 'border-border-strong text-fg hover:bg-surface-3'}"
                              onclick={() => {
                                const cur = d.policyForm[f.key].value
                                  .split(/[\n,]/)
                                  .map((x) => x.trim())
                                  .filter(Boolean);
                                c.setPolicyValue(
                                  f.key,
                                  (chosen ? cur.filter((x) => x !== p) : [...cur, p]).join(", "),
                                );
                              }}>{p}</button>
                          {/each}
                        </div>
                        <Input
                          size="sm"
                          class="mt-1 font-mono"
                          aria-label={f.label}
                          aria-describedby={described}
                          invalid={!!fieldErr}
                          title={fieldTitle(f)}
                          placeholder="comma-separated preset names"
                          value={d.policyForm[f.key].value}
                          oninput={(e) => c.setPolicyValue(f.key, e.currentTarget.value)} />
                      {:else}
                        <Textarea
                          size="sm"
                          class="mt-1 font-mono"
                          rows={3}
                          aria-label={f.label}
                          aria-describedby={described}
                          invalid={!!fieldErr}
                          title={fieldTitle(f)}
                          placeholder="one per line"
                          value={d.policyForm[f.key].value}
                          oninput={(e) => c.setPolicyValue(f.key, e.currentTarget.value)} />
                      {/if}
                    {/if}
                  {/if}
                  {#if fieldErr}
                    <p id={errId} class="mt-1 text-2xs text-danger">{fieldErr}</p>
                  {:else if c.policyWarns[f.key]}
                    <p class="mt-1 text-2xs text-warn"
                      title="The stored value fails this console's check, but the server accepted it once, so saving other changes is not blocked. Edit it to clear the warning.">
                      Stored value: {c.policyWarns[f.key]}
                    </p>
                  {/if}
                  {#if !d.policyForm[f.key]?.set}
                    <p class="mt-1 text-2xs text-muted">
                      Not set here → a lower-priority group supplies it, or {f.fallback}.
                    </p>
                  {/if}
                </div>
              </div>
            {/each}
          </div>
        {/if}
      {/each}

      <!-- Advanced: the keys the form does not render. Both halves matter —
           the fixed keys explain why they have no field, and the raw view is
           the only way to author a forward-compat key an unshipped agent
           build reads. -->
      {@render sectionHead(
        "advanced",
        "Advanced: fixed and forward-compat policy keys",
        "Raw JSON for keys this console does not model.",
      )}
      {#if c.openSections.advanced}
        <div class="rounded-control border border-border p-3 text-xs">
          <span class="text-sm font-medium">Fixed keys</span>
          <ul class="mt-1 space-y-1 text-muted">
            {#each Object.entries(RESERVED_POLICY_KEYS) as [key, why] (key)}
              <li>
                <code class="font-mono text-fg">{key}</code> — {why}
                {#if key in d.storedPolicy}
                  <span>(present in this group; preserved as-is)</span>
                {/if}
              </li>
            {/each}
          </ul>

          {#if c.unknownKeys.length || c.unparsedKeys.length}
            <Alert tone="warn" live={false} class="mt-3 text-xs">
              {#if c.unknownKeys.length}
                <p>
                  <b>{c.unknownKeys.length} key(s) this console does not model</b>
                  are in this group and are preserved untouched on save (the
                  policy schema allows forward-compat keys so a newer agent can
                  read them): <code class="font-mono">{c.unknownKeys.join(", ")}</code>.
                </p>
              {/if}
              {#if c.unparsedKeys.length}
                <p class="mt-1">
                  <b>Unexpected value shape</b> for
                  <code class="font-mono">{c.unparsedKeys.join(", ")}</code> — the
                  fields above show these as “Inherit” but the stored value is
                  kept as-is. Fix them in the raw JSON below.
                </p>
              {/if}
            </Alert>
          {/if}

          <Button size="sm" class="mt-3" aria-expanded={c.rawOpen} onclick={c.openRaw}>{c.rawOpen ? "Hide" : "Show"} raw policy JSON{c.rawPending ? " (unapplied edits)" : ""}</Button>
          {#if c.rawOpen}
            <p class="mt-2 text-muted">
              {#if c.rawPending}
                Your raw edit — <b>not applied yet</b>. Apply loads it into the
                fields (and from then on this pane follows them again); Discard
                drops it. Save waits until you do one or the other.
              {:else}
                The <code class="font-mono">policy</code> section as the fields
                above build it now — it follows every edit. Type here to change
                it, then Apply. The <code class="font-mono">settings</code>
                section is authored by the fields only — it is typed and rejects
                unknown keys.
              {/if}
            </p>
            <Field label="Raw policy JSON" error={c.rawError || undefined} class="mt-1">
              <Textarea
                size="sm"
                class="font-mono"
                rows={10}
                title="This group's whole policy section, including keys this console does not render (those round-trip untouched). Editing here is how you set a key the form has no field for."
                value={c.rawText}
                oninput={(e) => (c.rawEdit = e.currentTarget.value === c.rawLive ? null : e.currentTarget.value)} />
            </Field>
            <div class="mt-1 flex flex-wrap gap-2">
              <Button size="sm" disabled={!c.rawPending} onclick={c.applyRaw}>Apply JSON to the fields</Button>
              <Button size="sm" variant="ghost" disabled={c.rawEdit === null} onclick={c.discardRaw}>Discard raw edits</Button>
            </div>
          {/if}
        </div>
      {/if}

      <!-- Publish. Two buttons because they are two different acts, not one act
           with a checkbox: "apply now" makes the new version current for every
           member on its next poll; a phased rollout leaves current_version alone
           and widens coverage by tier, so cancelling it ROLLS BACK the agents
           already covered. The buttons sit in the dialog footer. -->
      <div class="border-t border-border pt-3">
        {#if c.shadowedKeys.length}
          <!-- Layering preview, computed client-side because the draft is not
               saved yet. Amber rather than red: being overridden is a normal,
               intended state — it is only a surprise when nobody said so. -->
          <Alert tone="warn" live={false} class="mb-3 text-xs">
            <span title="These keys are set by a group with a HIGHER priority, which applies after this one. For any agent that is in both groups, that group's value wins. Agents in this group but not that one still get the value you set here.">
              <b>Overridden for agents that are also in a higher-priority group:</b>
              {#each c.shadowedKeys as s, i (s.key)}{i > 0 ? ", " : " "}<code class="font-mono">{s.key}</code> (by {s.by}){/each}
            </span>
          </Alert>
        {/if}
        {#if d.id !== null}
          <Field label="Change note (optional)">
            <Input
              title="Stored on the published snapshot and shown in the version history. The only place the reason for a change survives."
              placeholder="why this change"
              bind:value={d.note} />
          </Field>
        {/if}

        {#if c.rolloutOpen}
          <div class="mt-3 rounded-control border border-border p-3">
            <div class="flex flex-wrap items-center gap-2">
              <span class="text-sm font-medium">Phased rollout</span>
              <span class="text-xs text-muted">
                up to {MAX_ROLLOUT_TIERS} tiers · percent of the fleet, and how long
                to wait after the previous tier
              </span>
              <div class="grow"></div>
              <Button size="sm" variant="ghost" onclick={() => (c.rolloutOpen = false)}>cancel rollout</Button>
            </div>
            <p class="mt-1 text-xs text-muted">
              Coverage is picked by a stable hash of each agent's id, so an agent
              never flaps in and out between polls. Members outside the active
              tier keep receiving version {d.currentVersion} until the last
              tier completes.
            </p>
            {#each c.tiers as t, i (i)}
              <div class="mt-2 flex flex-wrap items-end gap-2">
                <span class="pb-1.5 text-xs text-muted">Tier {i + 1}</span>
                <Field label="percent" class="w-24">
                  <Input
                    type="number"
                    min="1"
                    max="100"
                    title="Share of the fleet receiving the new version once this tier activates. Strictly ascending across tiers; the last tier must be 100."
                    bind:value={t.percent} />
                </Field>
                <Field label="delay (minutes)" class="w-28">
                  <Input
                    type="number"
                    min="0"
                    title="How long to wait after the PREVIOUS tier activated before this one does. For tier 1 the wait counts from the rollout's start."
                    bind:value={t.delay_minutes} />
                </Field>
                <Button size="sm" variant="ghost" aria-label="Remove tier {i + 1}" onclick={() => (c.tiers = c.tiers.filter((_, j) => j !== i))}>remove</Button>
                <!-- The running sum, because each row's number is a delay after
                     the PREVIOUS tier and operators reliably read it as "minutes
                     from the start". -->
                <span class="pb-1.5 text-2xs text-muted"
                  title="Cumulative wait from the rollout's start until this tier activates — the sum of every delay up to and including this row.">
                  ≈ {tierEtaMinutes(c.tiers, i)} min after start
                </span>
              </div>
            {/each}
            <div class="mt-2 flex flex-wrap items-end gap-3">
              <Button size="sm" disabled={c.tiers.length >= MAX_ROLLOUT_TIERS} onclick={c.addTier}>+ add tier</Button>
              <Field label="start at (optional)" class="w-56">
                <Input
                  type="datetime-local"
                  title="When the first tier activates. Blank starts at central's next minute tick. Interpreted in this browser's timezone and sent as UTC."
                  bind:value={c.rolloutStartsAt} />
              </Field>
            </div>
            {#if c.tierError}
              <!-- Live validation of the tier list; it clears as the tiers are fixed. -->
              <Alert tone="danger" class="mt-2">{c.tierError}</Alert>
            {/if}
          </div>
        {/if}
      </div>
    </div>
  {/if}
{/snippet}

<!-- The dialog's footer row: the key count, Cancel and the publish buttons. -->
{#snippet groupDialogFooter(d: GroupForm, close: () => void)}
  <span class="mr-auto text-xs text-muted">
    {c.policyKeyCount} policy key(s) will be written for this group.
  </span>
  <Button onclick={close}>Cancel</Button>
  {#if d.id !== null && !c.rolloutOpen}
    <Button
      title="Publish the new version behind a tiered schedule instead of delivering it to every member at once."
      onclick={c.openRollout}>Save &amp; phased rollout…</Button>
  {/if}
  {#if c.rolloutOpen}
    <Button variant="primary" disabled={c.dialogBusy || c.tierError !== null} onclick={() => c.saveGroup("rollout")}>
      {c.dialogBusy ? "Publishing…" : "Publish with rollout"}
    </Button>
  {:else}
    <Button
      variant="primary"
      disabled={c.dialogBusy}
      title="Publish a new version immediately — every member receives it on its next poll (~1 min). Asks first, naming how many agents that is. A name/description/priority-only edit publishes nothing."
      onclick={() => c.saveGroup("now")}>
      {c.dialogBusy ? "Saving…" : d.id === null ? "Create" : "Save & apply now"}
    </Button>
  {/if}
{/snippet}

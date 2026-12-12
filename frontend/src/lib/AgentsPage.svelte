<script lang="ts">
  import { fmtDateTime } from "./format";
  import { onDestroy, onMount } from "svelte";
  import { usePolling, type Poller } from "./polling";
  import { refreshGate } from "./refreshGate";
  import type { Sub } from "./routes";
  import {
    COMMAND_HISTORY_LIMIT,
    actionErrorText,
    actionGate,
    commandRow,
    createEpochs,
    createRefreshKinds,
    invalidated,
    lastSeenText,
    mergeCommandHead,
    onlineState,
    purgeCascadeOffer,
    refreshParts,
    type CommandRow,
  } from "./agentsFleet";
  import { COPY_FAILED, copyText } from "./clipboard";
  import {
    Alert,
    Badge,
    Button,
    Checkbox,
    DataTable,
    Field,
    Input,
    Modal,
    ScrollRegion,
    Select,
    StateBlock,
    Textarea,
    confirm,
    toast,
    toneForStatus,
    type Tone,
  } from "./ui";
  import { intOrNull } from "./numInput";
  import {
    INV_MAX_ENTRIES,
    blankGroupForm,
    emitsInventory,
    groupConflict,
    groupSaveBody,
    groupToForm,
    inventoryNonDefault,
    reorderedIds,
    type GroupConflict,
    type GroupForm,
    type SelRow,
  } from "./configGroupPayload";
  import { focusPanel, focusRowButton } from "./rowPanel";
  import ScheduleField from "./ScheduleField.svelte";
  import {
    CAPABILITY_TOOLS,
    POLICY_FIELDS,
    POLICY_SECTIONS,
    RESERVED_POLICY_KEYS,
    buildPolicyDoc,
    formFromDoc,
    hasZoneSuffix,
    ignoredPolicySettings,
    policyWarnings,
    passthroughFromDoc,
    unknownPolicyKeys,
    unparsedPolicyKeys,
    validatePolicyForm,
    withZoneSuffix,
    type AgentCapabilities,
    type AgentPolicyDoc,
    type PolicyFieldSpec,
    type PolicyFormState,
  } from "./agentPolicyDoc";
  import {
    MAX_ROLLOUT_TIERS,
    describeRollout,
    mergeDocuments,
    provenanceFor,
    tierEtaMinutes,
    validateTiers,
    type ConfigLayer,
  } from "./configGroups";
  import {
    minimumsByName,
    toolChip,
    type HostToolMinimum,
  } from "./hostTools";
  import {
    agentAboutMarkdown,
    agentToolCell,
    buildRows,
    modulesSummary,
    orUnknown,
    rehashCell,
    toolPathCell,
    type AgentAbout,
    type AgentAboutModule,
    type AgentAboutTool,
  } from "./agentAbout";
  import {
    MAX_COLLECTORS,
    addCollectorName,
    collectorEditorFromFetch,
    collectorStanding,
    collectorsToSave,
    preservedUnknownCollectors,
    toggleCollector,
    type CollectorEditor,
  } from "./inventoryCollectors";
  import {
    ApiError,
    agentAbout,
    cancelAgentCommand,
    getAgentSummary,
    getEffectiveConfig,
    listAgentCommands,
    listAgents,
    listConfigGroupHistory,
    listConfigRollouts,
    listReleaseRollouts,
    createReleaseRollout,
    cancelReleaseRollout,
    promoteReleaseRollout,
    type ReleaseRolloutOut,
    listEnrollmentTokens,
    listPresets,
    mintEnrollmentToken,
    promoteConfigRollout,
    cancelConfigRollout,
    rollbackConfigGroup,
    setAgentConfigGroups,
    reextractAgent,
    reconcileAgent,
    inventoryAgent,
    rehashSweepAgent,
    revokeAgent,
    runAgentMaintenance,
    suspendAgent,
    triggerAgentUpdate,
    deleteAgent,
    revokeEnrollmentToken,
    listConfigGroups,
    listInventoryCollectors,
    listHostToolMinimums,
    createConfigGroup,
    updateConfigGroup,
    deleteConfigGroup,
    getConfigGroup,
    reorderConfigGroups,
    issueInstallerConfig,
    AGENT_LOG_LEVELS,
    SCAN_PRESET_NAMES,
    MAX_RETAIN_SNAPSHOTS,
    type AgentOut,
    type AgentCommandOut,
    type AgentFleetSummary,
    type EnrollmentTokenOut,
    type ConfigGroupOut,
    type ConfigVersionOut,
    type EffectiveConfigOut,
    type RolloutOut,
    type RolloutTier,
    type InstallerConfigOut,
    errorMessage,
  } from "./api";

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
  // Prefix for the few ids this page wires by hand (policy-field errors).
  const uid = $props.id();
  // `sub` is the section App resolved from `#/agents/<sub>` (routes.ts
  // SUBROUTES, gated by access.ts); the page does not split into sections yet.
  let { sub = null }: { sub?: Sub | null } = $props();
  // Errors by origin. The page load: a StateBlock in place of the page on the
  // first load, an Alert over the kept data on a later refresh. Every action
  // error sits beside the control that raised it, keyed by its row where the
  // control is per-row, until dismissed or retried.
  let loadError = $state("");
  let loaded = $state(false);
  /** Fleet row actions (update … delete, and the re-hash band check), by agent id. */
  let rowErr = $state<Record<string, string>>({});
  /** Saving an agent's configuration-group membership, by agent id. */
  let memberErr = $state<Record<string, string>>({});
  /** Revoking / deleting an enrollment token, by token hash. */
  let tokenErr = $state<Record<string, string>>({});
  /** Promote / cancel on a live rollout, by rollout id. */
  let rolloutErr = $state<Record<string, string>>({});
  /** Deleting a configuration group, by group id. */
  let groupErr = $state<Record<string, string>>({});
  /** The priority arrows of a configuration group, by group id. */
  let reorderErr = $state<Record<string, string>>({});
  let mintErr = $state("");
  let installerErr = $state("");
  let relErr = $state("");
  let agents = $state<AgentOut[]>([]);
  let tokens = $state<EnrollmentTokenOut[]>([]);
  let groups = $state<ConfigGroupOut[]>([]);
  let rollouts = $state<RolloutOut[]>([]);
  let summary = $state<AgentFleetSummary | null>(null);

  // Server-side pagination for the registered-agents table: a large fleet can
  // reach hundreds/thousands of agents, so the console only ever loads one
  // window. The status header keeps its own one-query /agents/summary tallies.
  const AGENTS_PAGE = 50;
  let agentsTotal = $state(0);
  let agentsOffset = $state(0);

  async function agentsPage(delta: number) {
    const next = agentsOffset + delta * AGENTS_PAGE;
    const lastStart = Math.max(0, (Math.ceil(agentsTotal / AGENTS_PAGE) - 1) * AGENTS_PAGE);
    agentsOffset = Math.max(0, Math.min(next, lastStart));
    await refresh();
  }

  // The row's online dot is the server's `online` flag (same threshold as the
  // fleet tiles); relative times are rendered against this ticking clock so
  // "2 min ago" keeps moving between polls.
  let now = $state(Date.now());

  async function refreshSummary() {
    try {
      summary = await getAgentSummary();
    } catch {
      /* transient — keep last-known tallies */
    }
  }

  // One refresh at a time (refreshGate.ts, P7). The 15 s poll makes a plain
  // call, which joins a run already in flight. Every mutation reloads through
  // `refresh()` — never a direct reload of one list — which requests a FULL
  // run and forces the gate: one trailing run after the current one, so what
  // it shows was fetched after the action and an older poll can never land
  // over it. The poll loads the current agents page, summary, rollouts, sweep
  // badges and the expanded row; only full runs load groups and tokens
  // (`refreshParts`, Node-tested).
  const refreshKinds = createRefreshKinds();
  const gatedRefresh = refreshGate(loadAll);
  const refresh = () => {
    refreshKinds.request();
    return gatedRefresh({ force: true });
  };

  async function loadAll() {
    const parts = refreshParts(refreshKinds.take());
    loadError = "";
    try {
      const [page, toks, grps] = await Promise.all([
        listAgents(AGENTS_PAGE, agentsOffset),
        parts.has("tokens") ? listEnrollmentTokens() : null,
        parts.has("groups") ? listConfigGroups() : null,
        // Live rollouts feed the rollouts card and the per-group status chip.
        // Swallowed on failure: a rollout read must not blank the fleet table.
        reloadRollouts(),
      ]);
      agents = page.items;
      agentsTotal = page.total;
      // A shrink (revoke-purge on the last page) can strand the offset past
      // the end — snap back and refetch the final page (inside the gate, so
      // no other refresh interleaves with it).
      if (agentsOffset > 0 && agentsOffset >= page.total) {
        agentsOffset = Math.max(0, (Math.ceil(page.total / AGENTS_PAGE) - 1) * AGENTS_PAGE);
        const last = await listAgents(AGENTS_PAGE, agentsOffset);
        agents = last.items;
        agentsTotal = last.total;
      }
      if (toks) tokens = toks;
      if (grps) groups = grps;
      const open = expanded && agents.some((a) => a.id === expanded) ? expanded : null;
      await Promise.all([
        refreshSummary(),
        refreshSweeps(),
        // Own error slots: a failed detail read must not blank the table.
        ...(open ? [loadEffective(open, true), refreshCommands(open)] : []),
      ]);
      loaded = true;
    } catch (e) {
      loadError = errorMessage(e);
    }
  }

  let poller: Poller | undefined;
  let clock: ReturnType<typeof setInterval> | undefined;
  onMount(() => {
    void refresh();
    loadToolMinimums();
    loadPresets();
    // The whole page rides one 15 s tick through the gate: the agents table
    // (status, last seen, online, update/suspend badges), the header tallies,
    // the sweep badges, rollouts (the engine promotes on central's own minute
    // tick) and the expanded row. A tick that lands mid-refresh joins it.
    poller = usePolling(() => gatedRefresh(), 15000);
    clock = setInterval(() => (now = Date.now()), 15000);
  });
  onDestroy(() => {
    poller?.stop();
    if (clock) clearInterval(clock);
  });

  function fmt(iso: string | null): string {
    return iso ? fmtDateTime(iso) : "—";
  }
  /** Countdown to a FUTURE timestamp, to the minute ("in 2h 15m"), with a
   *  "due now" floor — finer than the shared `relTime`'s "in 2 h". */
  function untilTime(iso: string | null): string {
    if (!iso) return "—";
    const s = Math.floor((new Date(iso).getTime() - now) / 1000);
    if (s <= 0) return "due now";
    if (s < 60) return `in ${s}s`;
    const m = Math.floor(s / 60);
    if (m < 60) return `in ${m}m`;
    const h = Math.floor(m / 60);
    if (h < 24) return `in ${h}h ${m % 60}m`;
    return `in ${Math.floor(h / 24)}d ${h % 24}h`;
  }
  // Compact tooltip from the agent's self-reported health snapshot (rides its
  // command poll; stored verbatim on the agent row). Before an agent's first
  // report there is none — the tooltip degrades to the last-seen timestamp alone.
  function healthTitle(a: AgentOut): string {
    const lines: string[] = [
      a.last_seen_at ? `last seen ${fmtDateTime(a.last_seen_at)}` : "never seen",
    ];
    const h = a.health;
    if (h) {
      if (typeof h.uptime_s === "number") {
        const s = h.uptime_s;
        const up = s >= 86400 ? `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h`
          : s >= 3600 ? `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
          : `${Math.floor(s / 60)}m`;
        lines.push(`uptime ${up}`);
      }
      if (typeof h.outbox_pending === "number") lines.push(`replication backlog ${h.outbox_pending} event${h.outbox_pending === 1 ? "" : "s"}`);
      if (typeof h.index_items === "number") lines.push(`local index ${h.index_items.toLocaleString()} items`);
      const scan = h.scan as Record<string, unknown> | undefined;
      if (scan && typeof scan.status === "string") {
        lines.push(`scan: ${scan.status}${typeof scan.seen === "number" ? ` (${scan.seen} seen)` : ""}`);
      }
      // Parity phase 3: the last re-extraction sweep. This tooltip is a FIXED
      // key list, so an agent-reported key that is not named here is collected
      // and stored and then never seen by anyone — the reason to render it is
      // that "has the backfill finished on this box" is otherwise only
      // answerable from the command history.
      const rx = h.reextract as Record<string, unknown> | undefined;
      if (rx && typeof rx.started === "string") {
        const enriched =
          typeof rx.extracted === "number" && typeof rx.seen === "number"
            ? ` (${rx.extracted.toLocaleString()} enriched of ${rx.seen.toLocaleString()} seen)`
            : "";
        const when =
          rx.complete && typeof rx.finished === "string"
            ? `completed ${fmtDateTime(rx.finished)}`
            : `in progress since ${fmtDateTime(rx.started)}`;
        lines.push(`re-extract: ${when}${enriched}`);
      }
      // QH-T6: the quick_hash migration. Same fixed-key-list caveat as the block
      // above — and this one has nowhere else to be seen at a glance, since
      // central cannot derive an agent's hash provenance from the catalogue.
      const rh = h.rehash as Record<string, unknown> | undefined;
      if (rh && typeof rh.started === "string") {
        // changed/verified stay apart: "0 corrected, 40,000 already correct" is
        // a converged agent, and summing them hides exactly that.
        const counts =
          typeof rh.changed === "number" && typeof rh.verified === "number"
            ? ` (${rh.changed.toLocaleString()} corrected, ${rh.verified.toLocaleString()} already correct)`
            : "";
        const when =
          rh.complete && typeof rh.finished === "string"
            ? `completed ${fmtDateTime(rh.finished)}`
            : `in progress since ${fmtDateTime(rh.started)}`;
        lines.push(`hash migration: ${when}${counts}`);
      }
      // 2026-08-10 local scan controls. Same reason as the re-extract block
      // above: this tooltip is a FIXED key list, so an agent-reported key that
      // is not named here is collected, stored, and then never seen by anyone.
      // Both of these change what the agent is DOING, so both have to surface:
      // an agent paused by its local operator looks identical to a healthy idle
      // one from central, and a locally-edited schedule means this agent's
      // group policy is not the whole story for it.
      if (h.local_scan_paused === true) lines.push("scanning paused locally (on the agent)");
      const lo = h.local_overrides as Record<string, unknown> | undefined;
      if (lo) {
        const bits: string[] = [];
        if (typeof lo.scan_cron === "string") bits.push(`cron ${lo.scan_cron}`);
        if (typeof lo.scan_interval_seconds === "number")
          bits.push(`every ${lo.scan_interval_seconds}s`);
        if (typeof lo.scan_on_start === "boolean")
          bits.push(`on start ${lo.scan_on_start ? "yes" : "no"}`);
        if (typeof lo.roots_edited_at === "string")
          bits.push(`roots edited ${fmtDateTime(lo.roots_edited_at)}`);
        if (bits.length) lines.push(`local overrides: ${bits.join(", ")}`);
      }
      // 2026-08-10 share mappings. Same fixed-key-list caveat as above. Central
      // renders network-open links from the hints these mappings produce, so a
      // fleet where nothing is mapped, or where an entry was skipped as
      // malformed, is invisible here without this line — the agent only ever
      // logs the skip.
      const sm = h.share_map as Record<string, unknown> | undefined;
      if (sm && typeof sm.roots === "number") {
        const mapped = typeof sm.mapped === "number" ? sm.mapped : 0;
        const rejected = typeof sm.rejected === "number" ? sm.rejected : 0;
        let line = `share map: ${mapped}/${sm.roots} scan root${sm.roots === 1 ? "" : "s"} resolve to a network location`;
        if (rejected > 0)
          line += `, ${rejected} malformed entr${rejected === 1 ? "y" : "ies"} skipped (fix them on the agent)`;
        lines.push(line);
      }
      if (a.health_at) lines.push(`health as of ${fmtDateTime(a.health_at)}`);
    }
    return lines.join("\n");
  }

  // The health snapshot is an opaque blob, so narrow the share-map counts once
  // here rather than at each use — the badge and the tooltip must agree on what
  // counts as an error.
  function shareMapRejects(a: AgentOut): number {
    const sm = a.health?.share_map as Record<string, unknown> | undefined;
    return sm && typeof sm.rejected === "number" ? sm.rejected : 0;
  }

  /** Online-cell badge: the server's flag; offline only stands out for an
   *  active agent (a pending or revoked one is expected to be offline). */
  const ONLINE_TONE = {
    online: toneForStatus("online"),
    offline: toneForStatus("offline"),
    idle: "neutral",
  } satisfies Record<string, Tone>;
  /** Enrollment-token status: active is usable, consumed is spent history, and
   *  anything else (expired) is the one that needs attention. */
  function tokenTone(s: string): Tone {
    if (s === "active") return "ok";
    if (s === "consumed") return "neutral";
    return "warn";
  }

  // --- configuration groups: the ONE grouping --------------------------------
  // `groups` arrives in MERGE order (the server sorts by priority then name), so
  // the table and every checkbox list below can render it as-is: top to bottom
  // reads as "what overrides what". Global is always first.
  const groupsById = $derived(new Map(groups.map((g) => [g.id, g])));

  /** The EXPLICIT groups an agent is in, in merge order. Global is implicit and
   *  deliberately not listed here — it is on every row, so printing it on every
   *  row would be noise; the effective-config viewer names it where it matters. */
  function groupsOf(a: AgentOut): ConfigGroupOut[] {
    return groups.filter((g) => !g.is_system && a.config_group_ids.includes(g.id));
  }

  async function reloadRollouts() {
    try {
      // No status filter = live only (scheduled + running), which is exactly
      // what the card renders. Finished rollouts are history, not status.
      rollouts = await listConfigRollouts();
    } catch {
      /* keep last-known — an advisory card must not fail the page */
    }
    try {
      relRollouts = await listReleaseRollouts();
    } catch {
      /* same */
    }
  }

  // --- phased BINARY release rollouts (roadmap §23) --------------------------
  // Same tier engine as the config rollouts; the target is a version string
  // central can offer (its baked agent version, or an uploaded signed release).
  let relRollouts = $state<ReleaseRolloutOut[]>([]);
  let relFormOpen = $state(false);
  let relVersion = $state("");
  let relTiers = $state<RolloutTier[]>([]);
  let relStartsAt = $state("");
  let relBusy = $state(false);
  const relTierError = $derived(relFormOpen ? validateTiers(relTiers) : null);
  /** Versions central is currently offering to at least one agent — the
   *  natural targets for a phased rollout (usually exactly one: the baked
   *  central version every stale agent would take). */
  const offerableVersions = $derived(
    Array.from(new Set(agents.map((a) => a.update_target).filter((v): v is string => !!v))),
  );
  function openRelForm() {
    relFormOpen = true;
    if (!relVersion) relVersion = offerableVersions[0] ?? "";
    if (!relTiers.length)
      relTiers = [
        { percent: 10, delay_minutes: 0 },
        { percent: 50, delay_minutes: 60 },
        { percent: 100, delay_minutes: 60 },
      ];
  }
  async function submitRelRollout() {
    if (relTierError || !relVersion.trim()) return;
    relBusy = true;
    relErr = "";
    try {
      await createReleaseRollout(relVersion.trim(), {
        tiers: relTiers,
        starts_at: relStartsAt ? new Date(relStartsAt).toISOString() : null,
      });
      relFormOpen = false;
      relStartsAt = "";
      invalidateEffective();
      await refresh();
    } catch (e) {
      relErr = `release rollout: ${errorMessage(e)}`;
    } finally {
      relBusy = false;
    }
  }
  async function promoteRelRollout(r: ReleaseRolloutOut) {
    const ok = await confirm({
      title: `Promote the ${r.release_version} rollout?`,
      message: `Promote the ${r.release_version} rollout to its next tier now? A tier only ever widens.`,
      confirmLabel: "Promote now",
    });
    if (!ok) return;
    rolloutBusy[r.id] = true;
    rolloutErr[r.id] = "";
    try {
      await promoteReleaseRollout(r.id);
      invalidateEffective();
      await refresh();
    } catch (e) {
      rolloutErr[r.id] = `promote: ${errorMessage(e)}`;
    } finally {
      rolloutBusy[r.id] = false;
    }
  }
  async function cancelRelRollout(r: ReleaseRolloutOut) {
    const ok = await confirm({
      title: `Cancel the phased rollout of ${r.release_version}?`,
      message:
        "Central STOPS OFFERING it to agents not yet covered. Nothing rolls back: an agent " +
        "that already swapped its binary keeps running it (only the agent's own boot-counter " +
        "rollback can un-install a binary). The version stays available — a per-agent update " +
        "click still applies it.",
      confirmLabel: "Cancel rollout",
      cancelLabel: "Keep rolling out",
    });
    if (!ok) return;
    rolloutBusy[r.id] = true;
    rolloutErr[r.id] = "";
    try {
      await cancelReleaseRollout(r.id);
      invalidateEffective();
      await refresh();
    } catch (e) {
      rolloutErr[r.id] = `cancel: ${errorMessage(e)}`;
    } finally {
      rolloutBusy[r.id] = false;
    }
  }

  // --- per-agent membership editing (agent detail row) -----------------------
  // A full REPLACE endpoint, so the editor holds a draft set and PUTs the whole
  // thing. Editing in place against `a.config_group_ids` would make each
  // checkbox its own round trip and let a slow response undo a later tick.
  let memberDraft = $state<Record<string, string[]>>({});
  let savingMembers = $state<Record<string, boolean>>({});

  const memberIds = (a: AgentOut): string[] => memberDraft[a.id] ?? a.config_group_ids;

  function toggleMembership(a: AgentOut, groupId: string, on: boolean) {
    const current = memberIds(a);
    memberDraft[a.id] = on
      ? [...current, groupId]
      : current.filter((id) => id !== groupId);
  }

  const membersDirty = (a: AgentOut): boolean => {
    const draft = memberDraft[a.id];
    if (!draft) return false;
    const before = [...a.config_group_ids].sort().join("|");
    return [...draft].sort().join("|") !== before;
  };

  async function saveMembership(a: AgentOut) {
    const ids = memberIds(a);
    // Consequential and fleet-visible (it changes the document the machine
    // receives), so it confirms like the other agent-scoped actions.
    const names = ids.map((id) => groupsById.get(id)?.name ?? id);
    const ok = await confirm({
      title: `Set agent "${a.name}" configuration groups?`,
      message: `Set agent "${a.name}" configuration groups to: ${
        names.length ? names.join(", ") : "(Global only)"
      }?`,
      details: [
        "Groups layer in priority order and the highest-priority group wins each key it sets.",
        "The new document lands on the agent's next poll (~1 min).",
      ],
      confirmLabel: "Save membership",
    });
    if (!ok) return;
    savingMembers[a.id] = true;
    memberErr[a.id] = "";
    try {
      const res = await setAgentConfigGroups(a.id, ids);
      a.config_group_ids = res.group_ids;
      agents = agents; // trigger reactivity
      delete memberDraft[a.id];
      // The membership change rewrites the effective document, so the cached
      // viewer payload is stale the instant this returns.
      invalidateEffective(a.id);
      toast(`Saved the configuration groups of "${a.name}". It picks them up at its next poll.`, { tone: "ok" });
      await refresh();
    } catch (e) {
      memberErr[a.id] = `configuration groups for ${a.name}: ${errorMessage(e)}`;
      delete memberDraft[a.id];
      await refresh(); // resync the checkboxes to server truth
    } finally {
      savingMembers[a.id] = false;
    }
  }

  // Per-agent "update at next check-in": queue a self_update command. The
  // button only renders when the list said update_available && !update_pending,
  // but a 409 can still race (someone else clicked / agent just updated) — the
  // refresh resyncs either way.
  let updating: Record<string, boolean> = $state({});
  async function updateAgentNow(id: string, name: string) {
    updating[id] = true;
    rowErr[id] = "";
    try {
      await triggerAgentUpdate(id);
      toast(`Update queued for "${name}". It applies at the agent's next check-in.`, { tone: "ok" });
      await refresh();
    } catch (e) {
      rowErr[id] = `update ${name}: ${errorMessage(e)}`;
      await refresh();
    } finally {
      updating[id] = false;
    }
  }

  // Suspend/resume + local maintenance (2026-08-09): queue agent-scoped
  // commands, applied at the next check-in; `health.suspended` is the applied
  // truth the badge renders (so a just-clicked suspend shows after ~1 min).
  let suspending: Record<string, boolean> = $state({});
  async function toggleSuspend(a: AgentOut) {
    const want = !a.health?.suspended;
    if (
      want &&
      !(await confirm({
        title: `Suspend agent "${a.name}"?`,
        message:
          "It stops scanning and replicating until resumed (it keeps checking in for commands, so you can resume it from here).",
        confirmLabel: "Suspend",
      }))
    )
      return;
    suspending[a.id] = true;
    rowErr[a.id] = "";
    try {
      await suspendAgent(a.id, want);
      toast(
        `${want ? "Suspend" : "Resume"} queued for "${a.name}". It applies at the agent's next check-in; the badge follows its next health report.`,
        { tone: "ok" },
      );
      await refresh();
    } catch (e) {
      rowErr[a.id] = `suspend ${a.name}: ${errorMessage(e)}`;
    } finally {
      suspending[a.id] = false;
    }
  }

  let maintaining: Record<string, boolean> = $state({});
  async function maintainAgent(a: AgentOut) {
    maintaining[a.id] = true;
    rowErr[a.id] = "";
    try {
      await runAgentMaintenance(a.id);
      toast(`Maintenance queued for "${a.name}". Follow it in the row's command history.`, { tone: "ok" });
      await refresh();
    } catch (e) {
      rowErr[a.id] = `maintenance ${a.name}: ${errorMessage(e)}`;
    } finally {
      maintaining[a.id] = false;
    }
  }

  // Re-extract (extraction parity phase 3, 2026-08-10): the agent sweeps its
  // EXISTING local index and re-runs extraction over items a scan will never
  // touch again — everything catalogued before `extract_enabled` was on, or
  // before that host gained ffprobe/exiftool/poppler/tesseract. Central holds
  // no cursor: it enqueues the command and the agent resumes its own sweep.
  let reextracting: Record<string, boolean> = $state({});
  // Agent ids with a queued/in-flight `reextract`. The equivalent flag for
  // self_update (`update_pending`) is computed on the agents list; there is no
  // per-kind flag for this one, so the page asks the command endpoint directly —
  // TWO requests for the whole table (pending + picked_up), not one per row.
  let sweeping = $state<Set<string>>(new Set());
  // Agent ids with a queued/in-flight `rehash_sweep` (QH-T6). A SEPARATE set
  // from `sweeping`, not a merged one: the two sweeps have independent cursors
  // and independent 409 guards, so an agent can legitimately be running both,
  // and each button must disable only on its own kind.
  let rehashing = $state<Set<string>>(new Set());
  async function refreshSweeps() {
    try {
      const [queued, running, rhQueued, rhRunning] = await Promise.all([
        listAgentCommands(undefined, 200, { kind: "reextract", state: "pending" }),
        listAgentCommands(undefined, 200, { kind: "reextract", state: "picked_up" }),
        listAgentCommands(undefined, 200, { kind: "rehash_sweep", state: "pending" }),
        listAgentCommands(undefined, 200, { kind: "rehash_sweep", state: "picked_up" }),
      ]);
      sweeping = new Set([...queued, ...running].map((c) => c.agent_id));
      rehashing = new Set([...rhQueued, ...rhRunning].map((c) => c.agent_id));
    } catch {
      /* transient — keep the last-known sweep sets (the badges are advisory) */
    }
  }

  let reconciling: Record<string, boolean> = $state({});

  async function reconcileNow(a: AgentOut) {
    reconciling[a.id] = true;
    rowErr[a.id] = "";
    try {
      await reconcileAgent(a.id);
      toast(`Reconcile queued for "${a.name}". Follow it in the row's command history.`, { tone: "ok" });
      await refresh();
    } catch (e) {
      rowErr[a.id] = actionErrorText(e, `A reconcile is already queued or running on "${a.name}".`);
    } finally {
      reconciling[a.id] = false;
    }
  }

  // 2026-08-23: the run-it-now handle for host inventory (permission snapshots
  // included). Uses the agent's effective group inventory settings, so the
  // group dialog remains the one place the collectors/paths are authored.
  let inventorying: Record<string, boolean> = $state({});

  async function inventoryNow(a: AgentOut) {
    inventorying[a.id] = true;
    rowErr[a.id] = "";
    try {
      await inventoryAgent(a.id);
      toast(`Inventory queued for "${a.name}". Follow it in the row's command history.`, { tone: "ok" });
      await refresh();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        rowErr[a.id] = actionErrorText(e, `An inventory run is already queued or running on "${a.name}".`);
      } else if (e instanceof ApiError && e.status === 422) {
        rowErr[a.id] = `"${a.name}": ${errorMessage(e)} — see the agent's group settings, Inventory section.`;
      } else {
        rowErr[a.id] = errorMessage(e);
      }
    } finally {
      inventorying[a.id] = false;
    }
  }

  async function reextract(a: AgentOut) {
    // Fleet-visible and potentially hours long on a large index, so it confirms
    // first — same idiom as suspend/revoke (a confirm() naming the agent and
    // stating the cost).
    const ok = await confirm({
      title: `Re-extract metadata on agent "${a.name}"?`,
      message:
        "It sweeps every item in that agent's index and can run for hours on a large library. The sweep is resumable and re-emits metadata only — file contents never leave the agent.",
      confirmLabel: "Re-extract",
    });
    if (!ok) return;
    reextracting[a.id] = true;
    rowErr[a.id] = "";
    try {
      await reextractAgent(a.id);
      toast(`Re-extract queued for "${a.name}". Follow it in the row's command history.`, { tone: "ok" });
      await refresh();
    } catch (e) {
      // A plain 409 = the single-sweep guard (two sweeps would fight over one
      // cursor). A structured 409 (agent_pending) speaks for itself.
      rowErr[a.id] = `re-extract ${a.name}: ${actionErrorText(e, "a sweep is already running on this agent")}`;
      await refresh(); // resync the badge — a 409 means one IS in flight
    } finally {
      reextracting[a.id] = false;
    }
  }

  // Re-hash (quick_hash migration, QH-T6, 2026-08-12): the agent re-reads every
  // file in its index between 64 KiB and 128 KiB and corrects the hashes the
  // pre-2026-07-18 hasher got wrong (it read a fixed 64 KiB head and skipped the
  // rest of the band, producing false duplicates). Nothing else can fix those
  // rows: the agent's scan only re-hashes files whose size or mtime moved, and
  // central neither holds the files nor any hash provenance for agent rows.
  let rehashingNow: Record<string, boolean> = $state({});
  // Advanced knobs, per agent so two open rows cannot clobber each other's
  // draft. Empty string = "use the default", which is the case that must stay
  // one click away — the defect band is the right answer for ~every operator.
  let rehashBand: Record<string, { min: string; max: string; items: string }> = $state({});
  const bandOf = (id: string) => rehashBand[id] ?? { min: "", max: "", items: "" };

  async function rehashSweep(a: AgentOut) {
    const b = bandOf(a.id);
    const min = b.min.trim() === "" ? 65537 : Number(b.min);
    const max = b.max.trim() === "" ? 131072 : Number(b.max);
    const items = b.items.trim() === "" ? undefined : Number(b.items);
    rowErr[a.id] = "";
    if (!Number.isFinite(min) || !Number.isFinite(max) || min < 1 || min > max) {
      rowErr[a.id] = `re-hash ${a.name}: the size band must satisfy 0 < min ≤ max`;
      return;
    }
    // The confirm has to state the REAL cost, because this action's cost is
    // invisible from the console and lands entirely on someone else's machine:
    // it is a full read of every file in the band, over whatever network mount
    // that agent uses, for hours.
    const inBand = a.health?.index_items
      ? `That index holds about ${a.health.index_items.toLocaleString()} items in total; typically a few percent fall in this band. `
      : "";
    const ok = await confirm({
      title: `Re-hash files on agent "${a.name}"?`,
      message:
        `It re-reads EVERY indexed file between ${min.toLocaleString()} and ${max.toLocaleString()} bytes — ` +
        `the whole file, not a sample — to recompute its hashes. ${inBand}` +
        `On the live fleet this was ~99,000 files and ran for hours; over a network mount, longer.`,
      details: [
        "It is safe to stop (suspend the agent) and resume: the cursor is durable.",
        "Only files whose stored hash is actually wrong are re-sent, and file contents never leave the agent.",
      ],
      confirmLabel: "Re-hash",
    });
    if (!ok) return;
    rehashingNow[a.id] = true;
    try {
      await rehashSweepAgent(a.id, {
        min_size: min,
        max_size: max,
        ...(items !== undefined ? { max_items: items } : {}),
      });
      toast(`Re-hash queued for "${a.name}". Follow it in the row's command history.`, { tone: "ok" });
      await refresh();
    } catch (e) {
      // A plain 409 = the single-sweep guard (two sweeps would fight over one cursor).
      rowErr[a.id] = `re-hash ${a.name}: ${actionErrorText(e, "a hash migration is already running on this agent")}`;
      await refresh(); // resync the badge — a 409 means one IS in flight
    } finally {
      rehashingNow[a.id] = false;
    }
  }

  // --- per-agent detail: capabilities vs. effective policy -------------------
  // "Which of my settings does THIS agent actually honour?" Extraction capability
  // is a property of the agent HOST (ffprobe/tesseract/exiftool on PATH), not of
  // the build, so a fleet-wide `extract_ocr: true` can be silently dead on some
  // machines. The effective document is fetched LAZILY on expand — one request per
  // agent an operator actually opens, never one per table row.
  const EXTRACTION_FIELDS = POLICY_FIELDS.filter((f) => f.section === "extraction");

  let expanded = $state<string | null>(null);
  let effective = $state<Record<string, EffectiveConfigOut>>({});
  let effLoading = $state<Record<string, boolean>>({});
  let effError = $state<Record<string, string>>({});
  /** The FULL effective-configuration report is a second, opt-in disclosure
   *  inside the already-expanded detail row: ~30 keys with source badges is a
   *  wall, and the common question ("what will this agent ignore") is answered
   *  by the extraction summary above it. */
  let effFull = $state<Record<string, boolean>>({});

  const capsOf = (a: AgentOut): AgentCapabilities | null =>
    (a.capabilities as AgentCapabilities | null) ?? null;

  // Host-tool MINIMUM versions (2026-08-11). The per-agent judgement already
  // rides each row as `tool_verdicts` — central computes it, because the same
  // comparator has to judge central's own tools on the About page and two
  // implementations would eventually disagree. What this fetch adds is the
  // PROSE behind a verdict: the number and the one-line consequence that make
  // an amber chip actionable instead of merely alarming.
  //
  // Fetched once on mount (static, fleet-wide, ~7 rows) and deliberately
  // swallowed on failure: losing it costs a tooltip its numbers, and failing
  // the whole Agents page over a tooltip would be a far worse trade.
  let toolMinimums = $state<Record<string, HostToolMinimum>>({});
  async function loadToolMinimums() {
    try {
      toolMinimums = minimumsByName(await listHostToolMinimums());
    } catch {
      /* see above — the verdict still colours the chip */
    }
  }

  const TOOL_CHIP_TONE: Record<"ok" | "warn" | "muted", Tone> = {
    ok: "ok",
    // Amber is reserved for `outdated`, and matches the "this agent will ignore"
    // chips below: both mean "working, but not doing what you think".
    warn: "warn",
    muted: "neutral",
  };

  // The effective document changes whenever a group is saved, restored,
  // deleted or reordered, a membership changes, a rollout moves, or the agent
  // confirms a generation, so the cache is invalidated by every one of those
  // actions and the expanded row re-reads it on each poll. A load that started
  // before an invalidation is dropped when it lands (epochs).
  const effEpochs = createEpochs();

  /** `force` re-reads even when cached; with a cached value it revalidates
   *  quietly (no loading block, and a failed re-read keeps what is shown). */
  async function loadEffective(id: string, force = false) {
    if (!force && (effective[id] || effLoading[id])) return;
    const t = effEpochs.token(id);
    const quiet = force && !!effective[id];
    if (!quiet) {
      effLoading[id] = true;
      effError[id] = "";
    }
    try {
      const r = await getEffectiveConfig(id);
      if (effEpochs.current(id, t)) {
        effective[id] = r;
        effError[id] = "";
      }
    } catch (e) {
      if (!quiet && effEpochs.current(id, t)) effError[id] = errorMessage(e);
    } finally {
      if (!quiet && effEpochs.current(id, t)) effLoading[id] = false;
    }
  }

  /** Drop one agent's cached effective configuration, or every agent's when
   *  no id is given; the expanded row re-reads at once. */
  function invalidateEffective(agentId?: string) {
    effEpochs.invalidate(agentId);
    effective = invalidated(effective, agentId);
    if (agentId === undefined) effLoading = {};
    else delete effLoading[agentId];
    if (expanded && (agentId === undefined || agentId === expanded)) void loadEffective(expanded);
  }

  // --- per-agent command history (I21, ruling 8) ---------------------------------
  // The expanded row lists the agent's newest commands (state, times, failure
  // reason) with Cancel on queued ones. Newest-first with a keyset cursor
  // (`before` = the oldest id shown); the poll re-reads the head and keeps any
  // older pages already loaded.
  let cmdHistory = $state<Record<string, AgentCommandOut[]>>({});
  let cmdMore = $state<Record<string, boolean>>({});
  let cmdLoading = $state<Record<string, boolean>>({});
  let cmdOlderBusy = $state<Record<string, boolean>>({});
  let cmdError = $state<Record<string, string>>({});
  /** Cancel errors, by command id, shown beside the row. */
  let cmdCancelErr = $state<Record<string, string>>({});
  let cmdCancelling = $state<Record<string, boolean>>({});

  async function refreshCommands(agentId: string) {
    if (!cmdHistory[agentId]) cmdLoading[agentId] = true;
    try {
      const head = await listAgentCommands(agentId, COMMAND_HISTORY_LIMIT);
      const merged = mergeCommandHead(cmdHistory[agentId] ?? [], head);
      // Older pages kept: their "more" flag still stands. Otherwise the head
      // is the whole list and a full head means there may be older ones.
      if (merged.length === head.length) cmdMore[agentId] = head.length === COMMAND_HISTORY_LIMIT;
      cmdHistory[agentId] = merged;
      cmdError[agentId] = "";
    } catch (e) {
      cmdError[agentId] = errorMessage(e);
    } finally {
      cmdLoading[agentId] = false;
    }
  }

  async function olderCommands(agentId: string) {
    const list = cmdHistory[agentId] ?? [];
    const before = list[list.length - 1]?.id;
    if (!before) return;
    cmdOlderBusy[agentId] = true;
    try {
      const page = await listAgentCommands(agentId, COMMAND_HISTORY_LIMIT, { before });
      const cur = cmdHistory[agentId] ?? [];
      // A poll may have replaced the list meanwhile; append only where it
      // still ends at the cursor this page continues from.
      if (cur[cur.length - 1]?.id === before) {
        cmdHistory[agentId] = [...cur, ...page];
        cmdMore[agentId] = page.length === COMMAND_HISTORY_LIMIT;
      }
      cmdError[agentId] = "";
    } catch (e) {
      cmdError[agentId] = errorMessage(e);
    } finally {
      cmdOlderBusy[agentId] = false;
    }
  }

  async function cancelCommand(a: AgentOut, row: CommandRow) {
    const ok = await confirm({
      title: `Cancel the ${row.kind} command on "${a.name}"?`,
      message:
        "If the agent has not picked it up yet it never runs. If it already has, central marks it cancelled and ignores its result.",
      confirmLabel: "Cancel command",
      cancelLabel: "Keep it",
    });
    if (!ok) return;
    cmdCancelling[row.id] = true;
    cmdCancelErr[row.id] = "";
    try {
      const res = await cancelAgentCommand(row.id);
      toast(`The ${row.kind} command on "${a.name}" is now ${commandRow(res).state}.`, { tone: "ok" });
    } catch (e) {
      cmdCancelErr[row.id] = errorMessage(e);
    } finally {
      cmdCancelling[row.id] = false;
    }
    // Either way the row's state moved (or was already terminal): the forced
    // refresh re-reads the open row's history and the sweep badges.
    await refresh();
  }

  // Below-table panels (agent details, a history version's JSON) open from a
  // row button but render after the whole table, so opening one moves focus
  // to its heading and closing it from the panel returns focus to the row's
  // button. DataTable renders each cell twice (one copy hidden by CSS), so the
  // button is found by a data attribute and the visible copy is picked.
  const detailsId = (agentId: string) => `${uid}-details-${agentId}`;
  const historyJsonId = (seq: number) => `${uid}-history-json-${seq}`;

  async function toggleDetail(a: AgentOut) {
    if (expanded === a.id) {
      expanded = null;
      return;
    }
    expanded = a.id;
    void focusPanel(`${detailsId(a.id)}-heading`);
    // Forced: a cached document may be from before a change made while the
    // row was closed (only the open row is re-read by the poll).
    await Promise.all([loadEffective(a.id, true), refreshCommands(a.id)]);
  }

  function hideDetail(a: AgentOut) {
    expanded = null;
    void focusRowButton("data-details-for", a.id);
  }

  function toggleHistoryJson(h: ConfigVersionOut) {
    if (historyOpenSeq === h.seq) {
      historyOpenSeq = null;
      return;
    }
    historyOpenSeq = h.seq;
    void focusPanel(`${historyJsonId(h.seq)}-heading`);
  }

  function hideHistoryJson(h: ConfigVersionOut) {
    historyOpenSeq = null;
    void focusRowButton("data-json-for", String(h.seq));
  }

  // ---- per-agent About / dependency report (2026-08-11) --------------------
  //
  // The console could always answer "which build is this SERVER running" (the
  // About page) and knew exactly one string about a remote agent's software:
  // its `agent_version`. This panel is the agent-side equivalent — build stack,
  // Go module dependencies, and host tools with version, resolved PATH and
  // central's verdict.
  //
  // A THIRD, opt-in disclosure inside the already-expanded row, alongside the
  // effective-configuration one and for the same reason: it is long, and the
  // question it answers ("what exactly is installed over there") is a
  // deliberate investigation, not something to scroll past while checking
  // membership. The capability CHIPS above stay exactly as they are — they are
  // the at-a-glance view scanned across a fleet, this is the detailed view read
  // about one machine.
  //
  // Fetched lazily on first open, one request per agent an operator actually
  // asks about, and cached for the page's lifetime: it is a snapshot of what
  // the agent last reported, so re-fetching on every toggle would cost a
  // request to show the same bytes.
  let aboutOpen = $state<Record<string, boolean>>({});
  let about = $state<Record<string, AgentAbout>>({});
  let aboutLoading = $state<Record<string, boolean>>({});
  let aboutError = $state<Record<string, string>>({});
  /** The module table is collapsed inside the panel that is itself collapsed:
   *  ~120 rows of Go modules is the longest thing on this page by far, and it
   *  is read once a year when a CVE lands in a transitive dependency. */
  let modulesOpen = $state<Record<string, boolean>>({});
  let aboutCopied = $state<string | null>(null);

  async function toggleAbout(a: AgentOut) {
    aboutOpen[a.id] = !aboutOpen[a.id];
    if (aboutOpen[a.id]) await loadAbout(a);
  }

  async function loadAbout(a: AgentOut) {
    if (about[a.id] || aboutLoading[a.id]) return;
    aboutLoading[a.id] = true;
    aboutError[a.id] = "";
    try {
      about[a.id] = await agentAbout(a.id);
    } catch (e) {
      aboutError[a.id] = errorMessage(e);
    } finally {
      aboutLoading[a.id] = false;
    }
  }

  async function copyAbout(a: AgentOut) {
    const report = about[a.id];
    if (!report) return;
    if (!(await copyText(agentAboutMarkdown(report)))) return toast(COPY_FAILED, { tone: "warn" });
    aboutCopied = a.id;
    setTimeout(() => (aboutCopied = null), 2000);
  }

  /** Tone → classes for the About panel's cells. Same vocabulary the About page
   *  uses; `warn` stays reserved for a tool below its minimum so amber keeps
   *  meaning "act on this", and `bad` appears only for the path rule violation
   *  that must never happen. */
  const ABOUT_TONE_CLASS: Record<"ok" | "bad" | "warn" | "muted", string> = {
    ok: "text-fg",
    bad: "text-danger",
    warn: "text-warn",
    muted: "text-muted",
  };

  function fmtPolicyValue(v: unknown): string {
    if (v === undefined) return "not set";
    if (Array.isArray(v) || (v && typeof v === "object")) return JSON.stringify(v);
    return String(v);
  }

  /** The merged POLICY half of the delivered document: every top-level key except
   *  `group`, which is the settings section the composer folds in. Rendering the
   *  whole blob would show that nested object as one unreadable line. */
  function policyOf(eff: EffectiveConfigOut): Record<string, unknown> {
    const { group: _group, ...policy } = eff.document;
    return policy;
  }

  const settingsOf = (eff: EffectiveConfigOut): Record<string, unknown> =>
    (eff.document.group as Record<string, unknown> | undefined) ?? {};

  /** Keys in the merged policy that no POLICY_FIELDS entry renders — forward-compat
   *  keys from a newer agent build. Listed rather than hidden: they are part of
   *  what this agent receives, and silence would read as "not set". */
  function extraPolicyKeys(eff: EffectiveConfigOut): string[] {
    const known = new Set(POLICY_FIELDS.map((f) => f.key));
    return Object.keys(policyOf(eff))
      .filter((k) => !known.has(k))
      .sort();
  }

  async function dropAgent(id: string, name: string) {
    const ok = await confirm({
      title: `Revoke agent "${name}"?`,
      message: "It will be denied all replication/config access.",
      confirmLabel: "Revoke",
      tone: "danger",
    });
    if (!ok) return;
    rowErr[id] = "";
    try {
      await revokeAgent(id);
      toast(`Revoked "${name}".`, { tone: "ok" });
      await refresh();
    } catch (e) {
      rowErr[id] = errorMessage(e);
    }
  }
  // Hard delete: 409 while the agent still owns libraries/items — that message
  // surfaces verbatim (preserve the 409-owns-data messaging).
  async function purgeAgent(id: string, name: string) {
    const ok = await confirm({
      title: `DELETE agent "${name}" permanently?`,
      message: "This is a hard delete and cannot be undone. It only succeeds while the agent owns no libraries or items.",
      confirmLabel: "Delete agent",
      tone: "danger",
      typedName: name,
    });
    if (!ok) return;
    rowErr[id] = "";
    try {
      await deleteAgent(id);
      toast(`Deleted agent "${name}".`, { tone: "ok" });
      await refresh();
    } catch (e) {
      // The agent owns libraries/items (409 agent_owns_data): offer the
      // one-action cascade instead of sending the operator off to delete each
      // library by hand first. Keyed on the code, never on the wording.
      const offer = purgeCascadeOffer(e);
      if (offer) {
        const cascade = await confirm({
          title: `Agent "${name}" still owns replicated data`,
          message: offer.message,
          details: [offer.detail, "This cannot be undone."],
          confirmLabel: "Delete agent and libraries",
          tone: "danger",
        });
        if (cascade) {
          try {
            await deleteAgent(id, true);
            toast(`Deleted agent "${name}" and its libraries.`, { tone: "ok" });
            await refresh();
            return;
          } catch (e2) {
            rowErr[id] = errorMessage(e2);
            return;
          }
        }
        return;
      }
      rowErr[id] = errorMessage(e);
    }
  }

  // --- enrollment tokens -----------------------------------------------------
  // The token carries group NAMES, not ids: it is minted before the agent
  // exists and is frequently pasted into an installer by hand. Every enrolling
  // agent joins Global regardless, so an empty selection is a valid, complete
  // answer rather than "no configuration".
  let newGroupNames = $state<string[]>([]);
  let newTtl = $state<number | undefined>(undefined);
  let minting = $state(false);
  let minted = $state<{ token: string; expires_at: string } | null>(null);
  let mintedCopied = $state(false);

  function toggleMintGroup(name: string, on: boolean) {
    newGroupNames = on
      ? [...newGroupNames, name]
      : newGroupNames.filter((n) => n !== name);
  }

  async function mint() {
    minting = true;
    mintedCopied = false;
    mintErr = "";
    try {
      const r = await mintEnrollmentToken(newGroupNames, newTtl || undefined);
      minted = { token: r.token, expires_at: r.expires_at };
      await refresh();
    } catch (e) {
      mintErr = errorMessage(e);
    } finally {
      minting = false;
    }
  }
  async function copyMinted() {
    if (minted) mintedCopied = await copyText(minted.token);
  }
  async function dropToken(hash: string, force = false) {
    if (
      force &&
      !(await confirm({
        title: "Delete this token row?",
        message: "Delete this consumed token row? Its consumed-by link is preserved in the audit log.",
        confirmLabel: "Delete",
        tone: "danger",
      }))
    )
      return;
    tokenErr[hash] = "";
    try {
      await revokeEnrollmentToken(hash, force);
      await refresh();
    } catch (e) {
      tokenErr[hash] = errorMessage(e);
    }
  }

  // --- console installer -----------------------------------------------------
  let insName = $state("");
  // Ids here (unlike the token mint): the installer request resolves them
  // server-side and writes the resulting NAMES into the sidecar.
  let insGroupIds = $state<string[]>([]);
  let insLogLevel = $state("");

  function toggleInsGroup(id: string, on: boolean) {
    insGroupIds = on ? [...insGroupIds, id] : insGroupIds.filter((g) => g !== id);
  }
  let issuing = $state(false);
  let installer = $state<InstallerConfigOut | null>(null);
  let sidecarCopied = $state(false);
  let hintCopied = $state<string | null>(null);

  const sidecarJson = $derived(installer ? JSON.stringify(installer.sidecar, null, 2) : "");

  async function issueInstaller() {
    issuing = true;
    sidecarCopied = false;
    hintCopied = null;
    installerErr = "";
    try {
      installer = await issueInstallerConfig({
        agent_name: insName.trim() || null,
        config_group_ids: insGroupIds,
        log_level: insLogLevel || null,
      });
      await refresh(); // the mint created a new token row
    } catch (e) {
      installerErr = errorMessage(e);
    } finally {
      issuing = false;
    }
  }
  async function copySidecar() {
    if (sidecarJson) sidecarCopied = await copyText(sidecarJson);
  }
  function downloadSidecar() {
    if (!sidecarJson) return;
    const blob = new Blob([sidecarJson], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "filearr-agent.json";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }
  async function copyHint(os: "windows" | "linux" | "macos") {
    if (!installer) return;
    if (await copyText(installer.install_hint[os])) hintCopied = os;
  }

  // --- config-group CRUD dialog ---------------------------------------------
  /** Advanced blocks stay collapsed until asked for. */
  let advancedOpen = $state(false);
  let dialog = $state<GroupForm | null>(null);
  let dialogError = $state("");
  /** A 409 the footer offers a way out of (reload / cancel rollout and publish). */
  let dialogConflict = $state<GroupConflict | null>(null);
  /** The publish mode of the attempt that hit `rollout_active`, for the retry. */
  let conflictMode = $state<"now" | "rollout">("now");
  let dialogBusy = $state(false);

  // Discard check for the dialog (Modal `dirty`): the form as it was opened,
  // and the inventory collectors it was opened with (the collector editor
  // lives outside the form and loads after it opens).
  let dialogBaseline = "";
  let collectorBaseline = "";
  // The phased-rollout draft (tiers + start time) lives in the footer, outside
  // the form, so it has its own baseline.
  let rolloutBaseline = "";
  const collectorKey = (names: string[]): string => [...names].sort().join("\n");
  const rolloutKey = (): string => JSON.stringify([tiers, rolloutStartsAt]);
  function markDialogClean(storedCollectors: string[]) {
    dialogBaseline = JSON.stringify(dialog);
    collectorBaseline = collectorKey(storedCollectors);
    rolloutBaseline = rolloutKey();
  }
  function dialogDirty(): boolean {
    if (!dialog) return false;
    if (rawPending) return true;
    if (JSON.stringify(dialog) !== dialogBaseline) return true;
    if (rolloutKey() !== rolloutBaseline) return true;
    return collectorKey(collectorsToSave(collectorEditor, dialog.collectorsText)) !== collectorBaseline;
  }
  /** The live rollout of the group being edited: from the polled rollouts list
   *  (so it follows the tiers and disappears when done), else the group row's. */
  const dialogRollout = $derived.by(() => {
    const id = dialog?.id;
    if (!id) return null;
    const live = rollouts.find((r) => r.group_id === id && (r.status === "scheduled" || r.status === "running"));
    if (live) return live;
    return groups.find((g) => g.id === id)?.active_rollout ?? null;
  });
  /** The lifecycle one-liner is fetched from this origin into an elevated shell. */
  const plainHttp = location.protocol === "http:";
  const dialogTitle = $derived(
    !dialog
      ? ""
      : dialog.id === null
        ? "New configuration group"
        : dialog.isSystem
          ? "Edit the Global group"
          : `Edit “${dialog.name}”`,
  );

  // --- dialog section accordion ----------------------------------------------
  // The dialog now holds ~40 fields (settings + every policy key), so everything
  // except General is COLLAPSED on open. An accordion beats a sidebar here
  // because the sections are of wildly different heights and an operator
  // usually came to change exactly one thing.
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

  let openSections = $state<Record<string, boolean>>({ general: true });
  const toggleSection = (id: string) => (openSections[id] = !openSections[id]);

  /** Known preset names for the policy form's preset check. Static and small;
   *  a failure degrades to server-side validation only. */
  let presetNames = $state<string[]>([]);
  async function loadPresets() {
    try {
      presetNames = (await listPresets()).presets.map((p) => p.name);
    } catch {
      presetNames = [];
    }
  }

  const policyErrors = $derived(
    dialog
      ? validatePolicyForm(dialog.policyForm, { knownPresets: presetNames, stored: dialog.storedPolicy })
      : {},
  );
  /** Stored, unedited values the client check would refuse: shown, not blocking. */
  const policyWarns = $derived(dialog ? policyWarnings(dialog.policyForm, dialog.storedPolicy) : {});
  const policyDraft = $derived(
    dialog ? buildPolicyDoc(dialog.policyForm, dialog.policyPassthrough) : {},
  );
  const unknownKeys = $derived(dialog ? unknownPolicyKeys(dialog.storedPolicy) : []);
  const unparsedKeys = $derived(
    dialog ? unparsedPolicyKeys(dialog.storedPolicy, dialog.policyForm) : [],
  );

  /** Number of policy keys this group will contribute to the merge. `0` is a
   *  perfectly good answer (a settings-only group) and reads better than a
   *  blank. */
  const policyKeyCount = $derived(Object.keys(policyDraft).length);

  /** Client-side merge PREVIEW: keys this draft sets that a HIGHER-priority
   *  group also sets, and therefore loses.
   *
   *  This is the "why is my value not applying" answer, and it is the one
   *  question the server cannot pre-answer — the document has not been saved
   *  yet. It runs the same layering the backend does (./configGroups, which is
   *  unit-tested against exactly that contract) over the draft plus every other
   *  group.
   *
   *  Deliberately phrased as a conditional: it compares against ALL groups, not
   *  the ones any particular agent is in, so the honest claim is "for an agent
   *  in both, that group wins" — never "this value is dead". */
  const shadowedKeys = $derived.by<{ key: string; by: string }[]>(() => {
    // Bound to a local so the null-narrowing survives into the callbacks below.
    const d = dialog;
    if (!d) return [];
    const draftId = d.id ?? "__draft__";
    const layers: ConfigLayer[] = [
      ...groups
        .filter((g) => g.id !== d.id)
        .map((g) => ({
          id: g.id,
          name: g.name,
          priority: g.priority,
          policy: g.policy,
        })),
      {
        id: draftId,
        name: d.name || "(this group)",
        priority: d.priority,
        policy: policyDraft,
      },
    ];
    const merged = mergeDocuments(layers);
    return Object.keys(policyDraft)
      .filter((k) => merged.provenance[`policy.${k}`]?.group_id !== draftId)
      .sort()
      .map((key) => ({
        key,
        by: merged.provenance[`policy.${key}`]?.group_name ?? "another group",
      }));
  });

  // --- policy field editing (tri-state) --------------------------------------
  // "Inherit (not set)" no longer means "fall back to a broader SCOPE": the key
  // is simply absent from this group's contribution, so a lower-priority group
  // — or the agent's built-in default — supplies it.
  function setBoolMode(key: string, mode: string) {
    if (!dialog) return;
    if (mode === "") dialog.policyForm[key] = { set: false, value: dialog.policyForm[key]?.value ?? "" };
    else dialog.policyForm[key] = { set: true, value: mode };
  }
  function setExplicit(key: string, on: boolean) {
    if (!dialog) return;
    dialog.policyForm[key] = { set: on, value: dialog.policyForm[key]?.value ?? "" };
  }
  function setPolicyValue(key: string, value: string) {
    if (!dialog) return;
    dialog.policyForm[key] = { set: true, value };
  }
  const boolMode = (key: string): string => {
    const s = dialog?.policyForm[key];
    return s?.set ? s.value : "";
  };
  const sectionFields = (section: string): PolicyFieldSpec[] =>
    POLICY_FIELDS.filter((f) => f.section === section);

  /** Hover text for a policy field's label and control: the visible hint plus
   *  the key and the absent-key behaviour — the two things needed before
   *  deciding whether this group should set it at all. */
  const fieldTitle = (f: PolicyFieldSpec): string =>
    `${f.label} (${f.key}) — ${f.hint} Not set here → a lower-priority group supplies it, or ${f.fallback}.`;

  // --- raw JSON escape hatch (extra="allow" keys) ----------------------------
  // The pane shows the policy section the fields build RIGHT NOW (derived, so
  // it follows every form edit). Typing in it starts a raw draft that stays
  // until Apply (loaded into the fields) or Discard; a pending draft counts
  // toward the dialog's `dirty` and blocks Save, so it is never silently
  // dropped nor silently sent.
  let rawOpen = $state(false);
  let rawEdit = $state<string | null>(null);
  let rawError = $state("");
  const rawLive = $derived(JSON.stringify(policyDraft, null, 2));
  const rawText = $derived(rawEdit ?? rawLive);
  const rawPending = $derived(rawEdit !== null && rawEdit !== rawLive);

  function openRaw() {
    rawOpen = !rawOpen;
    rawError = "";
  }
  function discardRaw() {
    rawEdit = null;
    rawError = "";
  }
  function applyRaw() {
    if (!dialog) return;
    rawError = "";
    let parsed: unknown;
    try {
      parsed = JSON.parse(rawText);
    } catch (e) {
      rawError = `Not valid JSON: ${errorMessage(e)}`;
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      rawError = "The policy section must be a JSON object.";
      return;
    }
    const doc = parsed as AgentPolicyDoc;
    dialog.policyForm = formFromDoc(doc);
    dialog.policyPassthrough = passthroughFromDoc(doc, dialog.policyForm);
    rawEdit = null; // the pane follows the fields again
  }

  // --- phased rollout (dialog footer) ----------------------------------------
  // Publishing with tiers leaves `current_version` alone: uncovered agents keep
  // the old document and each tier widens the hash-bucket share that receives
  // the new one. Cancelling mid-flight therefore ROLLS BACK the covered agents.
  let rolloutOpen = $state(false);
  let tiers = $state<RolloutTier[]>([]);
  let rolloutStartsAt = $state("");
  const tierError = $derived(rolloutOpen ? validateTiers(tiers) : null);

  function openRollout() {
    rolloutOpen = true;
    if (!tiers.length) {
      // A sane default an operator can accept as-is: a small first wave, a half
      // fleet an hour later, everyone an hour after that.
      const untouched = rolloutKey() === rolloutBaseline;
      tiers = [
        { percent: 10, delay_minutes: 0 },
        { percent: 50, delay_minutes: 60 },
        { percent: 100, delay_minutes: 60 },
      ];
      // Seeding the default is not an edit: only a change to it is dirty.
      if (untouched) rolloutBaseline = rolloutKey();
    }
  }
  function addTier() {
    if (tiers.length >= MAX_ROLLOUT_TIERS) return;
    const last = tiers[tiers.length - 1];
    tiers = [
      ...tiers,
      { percent: Math.min(100, (last?.percent ?? 0) + 25), delay_minutes: 60 },
    ];
  }

  // --- version history (in-dialog view) --------------------------------------
  let historyView = $state(false);
  let historyRows = $state<ConfigVersionOut[]>([]);
  let historyLoading = $state(false);
  let historyError = $state("");
  let historyOpenSeq = $state<number | null>(null);

  async function openHistory() {
    if (!dialog?.id) return;
    historyView = true;
    historyOpenSeq = null;
    historyLoading = true;
    historyError = "";
    try {
      historyRows = await listConfigGroupHistory(dialog.id, 20);
    } catch (e) {
      historyError = errorMessage(e);
    } finally {
      historyLoading = false;
    }
  }

  async function restoreVersion(v: ConfigVersionOut) {
    if (!dialog?.id) return;
    const ok = await confirm({
      title: `Restore version ${v.version} of "${dialog.name}"?`,
      message:
        "It is copied forward as a NEW version and published IMMEDIATELY — " +
        "reverting a bad configuration should not wait behind a rollout, so " +
        "any live rollout for this group is cancelled and the agents it had " +
        "already covered fall back with everyone else. Unsaved edits in this " +
        "dialog are discarded.",
      confirmLabel: "Restore and publish",
    });
    // The dialog may have been closed while the confirm was up.
    if (!ok || !dialog?.id) return;
    dialogBusy = true;
    dialogError = "";
    try {
      const g = await rollbackConfigGroup(dialog.id, v.version);
      historyView = false;
      openEdit(g); // re-seed the form from what is now stored
      invalidateEffective();
      await refresh();
    } catch (e) {
      dialogError = errorMessage(e);
    } finally {
      dialogBusy = false;
    }
  }

  // --- inventory-collector picker (see ./inventoryCollectors) ----------------
  // The vocabulary used to be an operator's guess: a comma-separated box whose
  // legal values only existed in the agent's Go source. It is now a checkbox
  // list built from GET /agents/inventory-collectors — admin-only and a query
  // over the agents table, so it is fetched when the dialog OPENS, never on page
  // load. `dialog.collectorsText` stays the live value while the request is in
  // flight and permanently if it fails, so a failure degrades to the old
  // free-text editing instead of an empty list that would read as "none exist".
  let collectorEditor = $state<CollectorEditor>({ mode: "loading" });
  let collectorAdd = $state("");
  let collectorAddError = $state("");
  /** A set inventory field writes the block regardless of the explicit tick. */
  const invForced = $derived(
    dialog ? inventoryNonDefault(dialog, collectorsToSave(collectorEditor, dialog.collectorsText)) : false,
  );

  // Guards against a slow response for a dialog the operator already closed
  // landing on top of the next one's (which would merge the WRONG group's
  // stored names, i.e. write group A's collectors into group B).
  let collectorReq = 0;

  async function loadCollectorCatalogue(stored: string[]) {
    const req = ++collectorReq;
    collectorEditor = { mode: "loading" };
    collectorAdd = "";
    collectorAddError = "";
    try {
      const catalogue = await listInventoryCollectors();
      if (req !== collectorReq) return;
      collectorEditor = collectorEditorFromFetch(stored, { ok: true, catalogue });
    } catch (e) {
      if (req !== collectorReq) return;
      collectorEditor = collectorEditorFromFetch(stored, {
        ok: false,
        error: errorMessage(e),
      });
    }
  }

  function setCollector(name: string, checked: boolean) {
    if (collectorEditor.mode !== "list") return;
    collectorEditor = {
      mode: "list",
      choices: toggleCollector(collectorEditor.choices, name, checked),
    };
  }

  function addCollector() {
    if (collectorEditor.mode !== "list") return;
    const res = addCollectorName(collectorEditor.choices, collectorAdd);
    collectorAddError = res.error;
    if (res.error) return;
    collectorEditor = { mode: "list", choices: res.choices };
    collectorAdd = "";
  }

  function emptySel(): SelRow {
    return { preset: "", pathsText: "", includeText: "", excludeText: "", enabled: true };
  }

  /** Reset every piece of dialog-adjacent state, so reopening never inherits
   *  the previous group's accordion, tier draft, history page or raw JSON. */
  function resetDialogChrome() {
    dialogError = "";
    dialogConflict = null;
    openSections = { general: true };
    rolloutOpen = false;
    tiers = [];
    rolloutStartsAt = "";
    historyView = false;
    historyRows = [];
    historyOpenSeq = null;
    historyError = "";
    rawOpen = false;
    rawEdit = null;
    rawError = "";
  }

  function openCreate() {
    resetDialogChrome();
    advancedOpen = false;
    dialog = blankGroupForm();
    markDialogClean([]);
    void loadCollectorCatalogue([]);
  }

  /** Fill the dialog from one group response (the list row, a PATCH/rollback
   *  response or a fresh GET): its `latest_version` becomes `if_version`. */
  function openEdit(g: ConfigGroupOut) {
    resetDialogChrome();
    const form = groupToForm(g);
    advancedOpen = form.permsConfigured;
    dialog = form;
    const stored = g.settings?.inventory?.collectors ?? [];
    markDialogClean(stored);
    // The STORED names drive the merge: any of them the catalogue does not know
    // comes back as a ticked "unrecognised" row, so an edit can never drop it.
    void loadCollectorCatalogue(stored);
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

  /** Publish the dialog. `mode` picks the publication strategy:
   *   - "now": the new version becomes `current_version` and every member gets
   *     it on its next poll;
   *   - "rollout": `current_version` stays put and the new version reaches the
   *     fleet through the tier schedule (server 422s if nothing actually
   *     changed — a rollout of an identical document would never finish
   *     meaning anything). */
  async function saveGroup(mode: "now" | "rollout" = "now", supersede = false) {
    if (!dialog) return;
    if (!dialog.name.trim()) {
      dialogError = "Name is required.";
      return;
    }
    if (Object.keys(policyErrors).length) {
      dialogError = "Fix the highlighted policy fields first.";
      return;
    }
    if (mode === "rollout") {
      const err = tierError ?? validateTiers(tiers);
      if (err) {
        dialogError = err;
        return;
      }
    }
    // Mirror the server bound so a typo doesn't cost a round trip.
    if (
      dialog.permsConfigured &&
      dialog.auditConfigured &&
      (!Number.isInteger(dialog.auditRetain) ||
        dialog.auditRetain < 1 ||
        dialog.auditRetain > MAX_RETAIN_SNAPSHOTS)
    ) {
      dialogError = `Audit "retain snapshots" must be a whole number from 1 to ${MAX_RETAIN_SNAPSHOTS}.`;
      return;
    }
    const collectors = collectorsToSave(collectorEditor, dialog.collectorsText);
    if (collectors.length > MAX_COLLECTORS) {
      dialogError = `At most ${MAX_COLLECTORS} inventory collectors can be selected (${collectors.length} selected).`;
      return;
    }
    // Only when the inventory block is written; a stray value in the dimmed
    // section must not block an unrelated edit.
    if (
      emitsInventory(dialog, collectors) &&
      dialog.invMaxEntries !== null &&
      intOrNull(dialog.invMaxEntries, INV_MAX_ENTRIES) === null
    ) {
      dialogError = `Inventory "max entries per run" must be a whole number from ${INV_MAX_ENTRIES.min.toLocaleString()} to ${INV_MAX_ENTRIES.max.toLocaleString()}, or blank for the agent default.`;
      return;
    }
    if (rawPending) {
      dialogError = "The raw policy JSON has edits that are not applied — Apply them to the fields, or Discard them, first.";
      return;
    }
    const body = groupSaveBody(dialog, {
      collectors,
      mode,
      tiers,
      startsAt: rolloutStartsAt ? new Date(rolloutStartsAt).toISOString() : null,
      supersede,
    });
    // "Save & apply now" on a group with members hands the new version to all
    // of them on their next poll — the rollout path has its own schedule, and
    // the supersede path already asked.
    if (body.kind === "update" && body.publishes && mode === "now" && !supersede && dialog.memberCount > 0) {
      const n = dialog.memberCount;
      const ok = await confirm({
        title: `Publish "${dialog.name.trim()}" now?`,
        message:
          `A new version applies immediately to ${n} agent${n === 1 ? "" : "s"} ` +
          `(${dialog.isSystem ? "the whole fleet" : "every member"}) on their next poll, about a minute. ` +
          "Use a phased rollout to reach them in tiers instead.",
        confirmLabel: `Apply to ${n} agent${n === 1 ? "" : "s"}`,
      });
      if (!ok || !dialog) return;
    }
    dialogBusy = true;
    dialogError = "";
    dialogConflict = null;
    conflictMode = mode;
    try {
      if (body.kind === "create") await createConfigGroup(body.body);
      else await updateConfigGroup(dialog.id!, body.body);
      dialog = null;
      invalidateEffective();
      await refresh();
    } catch (e) {
      // 409 version_conflict / rollout_active get an action beside Save; the
      // rest (422 unknown key / bad regex / bad cron / bad tiers / no document
      // change for a rollout, 409 duplicate name or Global's fixed fields,
      // 413) show the server's sentence.
      dialogConflict = groupConflict(e);
      if (!dialogConflict) dialogError = errorMessage(e);
    } finally {
      dialogBusy = false;
    }
  }

  /** The 409 rollout_active way out: cancel the live rollout and publish this
   *  draft, in one transaction, after saying what that does. */
  async function supersedeAndPublish(mode: "now" | "rollout") {
    if (!dialog || dialogConflict?.kind !== "rollout") return;
    const c = dialogConflict;
    const ok = await confirm({
      title: "Cancel the rollout and publish?",
      message:
        `The live rollout of version ${c.targetVersion ?? "?"} stops, and the agents it had ` +
        "already covered fall back with everyone else. This draft is then published " +
        (mode === "rollout" ? "behind its own tiers." : "to every member at once."),
      confirmLabel: "Cancel rollout and publish",
      tone: "danger",
    });
    if (!ok || !dialog) return;
    await saveGroup(mode, true);
  }

  /** The 409 version_conflict way out: refetch the group and refill the
   *  editor — discarding local edits only after the operator agrees. */
  async function reloadDialogGroup() {
    if (!dialog?.id) return;
    if (dialogDirty()) {
      const ok = await confirm({
        title: "Discard your edits and reload?",
        message:
          "The form is refilled with what is stored now, so your unsaved changes here are lost. " +
          "Note them down first if you want to re-apply them on top.",
        confirmLabel: "Discard and reload",
        tone: "danger",
      });
      if (!ok || !dialog?.id) return;
    }
    const id = dialog.id;
    dialogBusy = true;
    dialogError = "";
    try {
      const g = await getConfigGroup(id);
      if (dialog?.id !== id) return; // closed or switched while loading
      openEdit(g);
      invalidateEffective();
      await refresh();
    } catch (e) {
      dialogError = errorMessage(e);
    } finally {
      dialogBusy = false;
    }
  }

  async function removeGroup(g: ConfigGroupOut) {
    const n = g.member_count;
    const ok = await confirm({
      title: `Delete configuration group "${g.name}"?`,
      message:
        n > 0
          ? `${n} member agent(s) stop receiving its keys — each of those keys ` +
            "falls back to the next-highest group that sets it, or to the " +
            "agent's built-in default."
          : undefined,
      confirmLabel: "Delete group",
      tone: "danger",
    });
    if (!ok) return;
    groupErr[g.id] = "";
    try {
      await deleteConfigGroup(g.id);
      invalidateEffective();
      await refresh();
    } catch (e) {
      groupErr[g.id] = errorMessage(e);
    }
  }

  // --- priority reordering (groups table) ------------------------------------
  // One POST of the complete non-system order (the server renumbers inside one
  // transaction, so ties and a third group's number can never decide the
  // result). Arrows rather than a drag handle: no DnD dependency. Deliberately
  // NOT confirm()-guarded — it is a one-click-reversible move whose result is
  // visible in the row order immediately, and a prompt per arrow press would
  // make reordering unusable.
  let reordering = $state(false);
  /** Global is pinned at priority 0 and is never part of the movable run. */
  const reorderable = $derived(groups.filter((g) => !g.is_system));

  async function reorderGroup(g: ConfigGroupOut, dir: -1 | 1) {
    const ids = reorderedIds(groups, g.id, dir);
    if (!ids) return;
    reordering = true;
    reorderErr[g.id] = "";
    try {
      await reorderConfigGroups(ids);
    } catch (e) {
      // A 422 (the list moved under us: a group was added or deleted) says
      // why in plain words; the refresh below shows the real order.
      reorderErr[g.id] = `reorder ${g.name}: ${errorMessage(e)}`;
    } finally {
      invalidateEffective();
      await refresh();
      reordering = false;
    }
  }

  // --- live rollouts card ----------------------------------------------------
  let rolloutBusy = $state<Record<string, boolean>>({});

  /** One table for both kinds of live rollout: configuration rollouts first,
   *  then phased binary releases, each row tagged with its kind. */
  type RolloutRow =
    | { kind: "config"; key: string; r: RolloutOut }
    | { kind: "release"; key: string; r: ReleaseRolloutOut };
  const rolloutRows = $derived<RolloutRow[]>([
    ...rollouts.map((r) => ({ kind: "config" as const, key: `config:${r.id}`, r })),
    ...relRollouts.map((r) => ({ kind: "release" as const, key: `release:${r.id}`, r })),
  ]);

  async function promoteRollout(r: RolloutOut) {
    const ok = await confirm({
      title: `Promote "${r.group_name}" to the next tier now?`,
      message:
        `Version ${r.target_version} immediately reaches the next tier's share ` +
        "of the fleet instead of waiting out the configured delay. This cannot " +
        "be un-promoted — a tier only ever widens.",
      confirmLabel: "Promote now",
    });
    if (!ok) return;
    rolloutBusy[r.id] = true;
    rolloutErr[r.id] = "";
    try {
      await promoteConfigRollout(r.id);
      invalidateEffective();
      await refresh();
    } catch (e) {
      rolloutErr[r.id] = `promote ${r.group_name}: ${errorMessage(e)}`;
      await refresh();
    } finally {
      rolloutBusy[r.id] = false;
    }
  }

  async function cancelRollout(r: RolloutOut) {
    const ok = await confirm({
      title: `Cancel the rollout of version ${r.target_version} for "${r.group_name}"?`,
      message:
        `The group stays on its current version, so the ${r.covered_percent}% of ` +
        "agents already covered ROLL BACK to it on their next poll. The version " +
        "itself is kept — start a new rollout, or publish it immediately, to " +
        "deliver it later.",
      confirmLabel: "Cancel rollout",
      cancelLabel: "Keep rolling out",
    });
    if (!ok) return;
    rolloutBusy[r.id] = true;
    rolloutErr[r.id] = "";
    try {
      await cancelConfigRollout(r.id);
      invalidateEffective();
      await refresh();
    } catch (e) {
      rolloutErr[r.id] = `cancel ${r.group_name}: ${errorMessage(e)}`;
      await refresh();
    } finally {
      rolloutBusy[r.id] = false;
    }
  }
</script>

<!-- Honesty chip: the setting is validated, stored and delivered over the config
     channel, but no shipped agent build acts on it yet. Better to say so here
     than to let an operator conclude the fleet is misbehaving. Declared first
     because both the agent-detail panel and the group dialog render it. -->
{#snippet notEnforced(why: string)}
  <span title={why}><Badge tone="warn">not enforced yet</Badge></span>
{/snippet}

<!-- ---- registered-agents table cells ---------------------------------------
     DataTable renders each cell twice (table ≥md, card list <md), so nothing
     here carries an id, a bind:this or focus management. -->
{#snippet agentNameCell(a: AgentOut)}
  <span class="font-medium">{a.name}</span>
{/snippet}

{#snippet agentHostCell(a: AgentOut)}
  <span class="font-mono text-xs text-muted">{a.hostname}</span>
{/snippet}

{#snippet agentPlatformCell(a: AgentOut)}
  <span class="text-muted">{a.platform}</span>
{/snippet}

{#snippet agentStatusCell(a: AgentOut)}
  <Badge tone={toneForStatus(a.status)}>{a.status}</Badge>
{/snippet}

{#snippet agentOnlineCell(a: AgentOut)}
  {@const online = onlineState(a)}
  <div class="flex flex-wrap items-center gap-1" title={healthTitle(a)}>
    <!-- Offline only matters for an active agent; a pending or revoked one is
         expected to be offline, and its Status badge already says why. -->
    <Badge tone={ONLINE_TONE[online]}>{online === "online" ? "online" : "offline"}</Badge>
    <span
      class="text-xs tabular-nums text-muted"
      title="Last heartbeat: every authenticated request from the agent (command poll ~60s, update poll, replication) refreshes it.">{lastSeenText(a.last_seen_at, now)}</span>
    {#if a.health?.suspended}
      <span title="Operator-suspended: this agent is not scanning or replicating (self-reported at its last check-in). It still polls for commands — resume it with the actions on the right."><Badge tone="warn">suspended</Badge></span>
    {/if}
    {#if sweeping.has(a.id)}
      <span title="A re-extract sweep is queued or running: the agent is re-running extraction over its existing index and re-emitting the metadata. It resumes across restarts, so this can stay up for hours on a large library."><Badge tone="accent">re-extracting</Badge></span>
    {/if}
    {#if rehashing.has(a.id)}
      <span title="A hash migration is queued or running: the agent is re-reading every indexed file in the 64-128 KiB band to correct hashes computed before the 2026-07-18 fix. Expect sustained disk/network I/O on that machine; it resumes across restarts, so this can stay up for hours."><Badge tone="accent">re-hashing</Badge></span>
    {/if}
    {#if a.health?.central_maintenance}
      <span title="This agent observed central's maintenance mode and paused its replication push; local scanning continues and its backlog drains when maintenance ends."><Badge tone="info">backing off</Badge></span>
    {/if}
    {#if a.health?.local_scan_paused}
      <span title="An operator paused scanning from THIS AGENT's own web UI (allowed by the local_scan_control policy key). Replication is unaffected. Resume it there, or revoke the permission here — the central Suspend action is a separate, stronger hold that a local resume cannot lift."><Badge tone="warn">paused locally</Badge></span>
    {/if}
    {#if a.health?.local_overrides}
      <span title={healthTitle(a)}><Badge tone="accent">local settings</Badge></span>
    {/if}
    {#if shareMapRejects(a) > 0}
      <span title="This agent skipped one or more malformed share-map entries, so those scan roots report no network location. A bad entry is never fatal (share hints are best-effort), which is why it needs saying here. Fix FILEARR_AGENT_SHARE_MAP where the agent is deployed, or the mapping in the agent's own roots editor."><Badge tone="warn">share map errors</Badge></span>
    {/if}
    {#if a.last_auth_mode === "mtls"}
      <span title="Central verified this agent's last authenticated request via the mTLS proxy path (client-certificate SAN identity) — observed server-side, not self-reported."><Badge tone="ok">mTLS</Badge></span>
    {:else if a.last_auth_mode === "bearer"}
      <span title="This agent's last authenticated request used the interim bearer (fingerprint) path — it has not been switched to the mTLS endpoint yet. See the mode-flip runbook (docs: TLS)."><Badge>bearer</Badge></span>
    {/if}
  </div>
{/snippet}

<!-- NAMES, not a picker: an agent can be in many groups, so the cell reports
     and the details panel edits. Global is left out deliberately — it is on
     every row, so printing it on every row is noise; the effective-config
     viewer names it where the provenance actually matters. -->
{#snippet agentGroupsCell(a: AgentOut)}
  <div class="flex flex-wrap gap-1">
    {#each groupsOf(a) as g (g.id)}
      <span title={`Priority ${g.priority} — a higher priority applies later and wins the keys it sets. Current version ${g.current_version}.`}><Badge>{g.name}</Badge></span>
    {:else}
      <span class="text-2xs text-muted" title="This agent is only in the implicit Global group, so it receives the fleet-wide baseline and nothing else.">Global only</span>
    {/each}
  </div>
{/snippet}

{#snippet agentVersionCell(a: AgentOut)}
  <div class="flex flex-wrap items-center gap-1 text-muted">
    <span class="font-mono text-xs">{a.agent_version ?? "—"}</span>
    {#if a.update_pending}
      <span title={`Updating to ${a.update_target ?? "the current central version"} at its next check-in`}><Badge tone="info">update queued</Badge></span>
    {:else if a.update_available && a.capabilities?.container}
      <span title={`A newer agent build exists (${a.update_target}). This agent runs in a container, which updates by pulling the new agent image on its host — central never swaps binaries inside a container.`}><Badge tone="warn">newer image available</Badge></span>
    {:else if a.update_available && a.update_hold}
      <span title={`${a.update_target} is available but this agent's policy holds it: ${a.update_hold}. The update action still applies it immediately (the click is the authorization).`}><Badge>update held</Badge></span>
    {:else if a.update_available}
      <span title={`Central offers ${a.update_target}`}><Badge tone="warn">update available</Badge></span>
    {/if}
  </div>
{/snippet}

{#snippet agentActionsCell(a: AgentOut)}
  <div class="flex flex-wrap justify-end gap-1">
    <Button
      size="sm"
      variant="ghost"
      aria-expanded={expanded === a.id}
      aria-controls={expanded === a.id ? detailsId(a.id) : undefined}
      data-details-for={a.id}
      title="Show what this agent can actually do (advertised capabilities + host tools) and which of its effective policy settings it will ignore."
      onclick={() => toggleDetail(a)}>{expanded === a.id ? "hide" : "details"}</Button>
    {#if actionGate(a.status) === "pending"}
      <!-- No bound certificate yet: a command would sit queued (the server
           refuses with agent_pending), so none is offered. Revoke still is. -->
      <span
        class="self-center text-2xs text-muted"
        title="This agent has enrolled but has not checked in with its certificate yet. Commands become available once it does.">waiting for first check-in</span>
      <Button size="sm" variant="danger" onclick={() => dropAgent(a.id, a.name)}>revoke</Button>
    {:else if actionGate(a.status) === "actions"}
      {#if a.update_available && !a.update_pending && !a.capabilities?.container}
        <Button
          size="sm"
          variant="ghost"
          disabled={updating[a.id]}
          title={`Queue an update to ${a.update_target} — applied at the agent's next check-in (~1 min)`}
          onclick={() => updateAgentNow(a.id, a.name)}>update</Button>
      {/if}
      <Button
        size="sm"
        variant="ghost"
        disabled={suspending[a.id]}
        title={a.health?.suspended
          ? "Queue a resume — the agent restarts scanning + replication at its next check-in (~1 min)"
          : "Queue a suspend — the agent stops scanning + replicating at its next check-in (~1 min); it keeps checking in so it can be resumed"}
        onclick={() => toggleSuspend(a)}>{a.health?.suspended ? "resume" : "suspend"}</Button>
      <Button
        size="sm"
        variant="ghost"
        disabled={maintaining[a.id]}
        title="Queue a local maintenance pass: compact the agent's index (VACUUM), prune already-replicated outbox rows, sweep stale temp files. Runs at its next check-in; follow it in the command history under this row's details."
        onclick={() => maintainAgent(a)}>maintain</Button>
      <Button
        size="sm"
        variant="ghost"
        disabled={reconciling[a.id]}
        title="Queue an immediate full-manifest consistency sweep: the agent checks each root's complete index against central and re-syncs any drift (deletions missed while offline included). Normally automatic — the agent also catches up at startup when its last sweep is overdue — this is the run-it-now handle. Sets the 'Last reconcile' watermark that gates recycle-bin purge of this agent's items."
        onclick={() => reconcileNow(a)}>{reconciling[a.id] ? "queuing…" : "reconcile"}</Button>
      <Button
        size="sm"
        variant="ghost"
        disabled={inventorying[a.id]}
        title="Queue one host inventory run now — the same command the group schedule fires: this agent's effective group collectors (stat / owner / perms / permissions …) over the group's paths or preset. Permission snapshots, the drift report and the item-detail Permissions section all come from this. Runs at the agent's next check-in (~1 min); follow it in the command history under this row's details."
        onclick={() => inventoryNow(a)}>{inventorying[a.id] ? "queuing…" : "inventory"}</Button>
      <Button
        size="sm"
        variant="ghost"
        disabled={reextracting[a.id] || sweeping.has(a.id)}
        title="Re-run extraction across this agent's EXISTING index and re-emit the metadata — the catch-up for items scanned before extraction (or before ffprobe/exiftool/poppler/tesseract) was available on that host. Only extracted metadata is re-sent; file contents never leave the agent. Resumable, and a repeat run at an unchanged extraction configuration does nothing."
        onclick={() => reextract(a)}>{sweeping.has(a.id) ? "sweeping…" : "re-extract"}</Button>
      <!-- QH-T6, next to re-extract because they are the same SHAPE of action
           (an hours-long resumable sweep of the agent's existing index) even
           though they repair different things. The band/max_items knobs live
           in the expanded detail panel: the default IS the answer for almost
           everyone, and putting three number boxes in a table cell would imply
           otherwise. -->
      <Button
        size="sm"
        variant="ghost"
        disabled={rehashingNow[a.id] || rehashing.has(a.id)}
        title="Re-read every indexed file between 64 KiB and 128 KiB on this agent and correct its hashes. Files in that band were under-hashed before 2026-07-18 (only the first 64 KiB was read), which produced false duplicate detections; the agent's ordinary scan will never revisit them, because their size and modification time have not changed. Re-reads whole files for hours — only the rows whose hash is actually wrong are re-sent, and file contents never leave the agent. Open 'details' to change the size band."
        onclick={() => rehashSweep(a)}>{rehashing.has(a.id) ? "re-hashing…" : "re-hash"}</Button>
      <Button size="sm" variant="danger" onclick={() => dropAgent(a.id, a.name)}>revoke</Button>
    {/if}
    <Button
      size="sm"
      variant="danger"
      title="Hard delete — only while the agent owns no libraries/items"
      onclick={() => purgeAgent(a.id, a.name)}>delete</Button>
  </div>
  {#if rowErr[a.id]}
    <Alert tone="danger" class="mt-1 text-left" onDismiss={() => (rowErr[a.id] = "")}>{rowErr[a.id]}</Alert>
  {/if}
{/snippet}

<!-- ---- enrollment-token table cells ---------------------------------------- -->
{#snippet tokenHashCell(t: EnrollmentTokenOut)}
  <span class="font-mono text-xs">{t.token_hash.slice(0, 12)}…</span>
{/snippet}

{#snippet tokenGroupsCell(t: EnrollmentTokenOut)}
  <span title="Groups the enrolling agent joins on top of Global.">
    {t.config_group_names.length ? t.config_group_names.join(", ") : "Global only"}
  </span>
{/snippet}

{#snippet tokenStatusCell(t: EnrollmentTokenOut)}
  <Badge tone={tokenTone(t.status)}>{t.status}</Badge>
{/snippet}

{#snippet tokenExpiresCell(t: EnrollmentTokenOut)}
  <span class="text-muted">{fmt(t.expires_at)}</span>
{/snippet}

{#snippet tokenActionsCell(t: EnrollmentTokenOut)}
  <div class="flex flex-wrap justify-end gap-1">
    {#if t.status === "active"}
      <Button size="sm" variant="danger" onclick={() => dropToken(t.token_hash)}>revoke</Button>
    {:else}
      <Button size="sm" variant="danger" onclick={() => dropToken(t.token_hash, true)}>delete</Button>
    {/if}
  </div>
  {#if tokenErr[t.token_hash]}
    <Alert tone="danger" class="mt-1 text-left" onDismiss={() => (tokenErr[t.token_hash] = "")}>{tokenErr[t.token_hash]}</Alert>
  {/if}
{/snippet}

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
          disabled={rolloutBusy[r.id]}
          title="Advance to the next tier immediately instead of waiting out its delay."
          onclick={() => promoteRollout(r)}>promote now</Button>
      {/if}
      <Button
        size="sm"
        variant="danger"
        disabled={rolloutBusy[r.id]}
        title="Stop the rollout. The group stays on its current version, so agents already covered roll BACK to it on their next poll."
        onclick={() => cancelRollout(r)}>cancel</Button>
    {:else}
      {@const r = row.r}
      {#if r.status === "running"}
        <Button size="sm" variant="ghost" disabled={rolloutBusy[r.id]} onclick={() => promoteRelRollout(r)}>promote now</Button>
      {/if}
      <Button
        size="sm"
        variant="danger"
        disabled={rolloutBusy[r.id]}
        title="Stop OFFERING this version to agents not yet covered. Nothing rolls back — a binary already swapped in stays."
        onclick={() => cancelRelRollout(r)}>cancel</Button>
    {/if}
  </div>
  {#if rolloutErr[row.r.id]}
    <Alert tone="danger" class="mt-1 text-left" onDismiss={() => (rolloutErr[row.r.id] = "")}>{rolloutErr[row.r.id]}</Alert>
  {/if}
{/snippet}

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
        disabled={reordering || reorderable[0]?.id === g.id}
        title="Apply this group EARLIER (lower priority), so groups below it can override it."
        onclick={() => reorderGroup(g, -1)}><span aria-hidden="true">↑</span></Button>
      <Button
        size="sm"
        variant="ghost"
        aria-label="Apply {g.name} later"
        disabled={reordering || reorderable[reorderable.length - 1]?.id === g.id}
        title="Apply this group LATER (higher priority), so it overrides the groups above it."
        onclick={() => reorderGroup(g, 1)}><span aria-hidden="true">↓</span></Button>
    {/if}
  </span>
  {#if reorderErr[g.id]}
    <Alert tone="danger" class="mt-1" onDismiss={() => (reorderErr[g.id] = "")}>{reorderErr[g.id]}</Alert>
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
    <span title={`Version ${g.active_rollout.target_version} is being delivered in ${g.active_rollout.tiers.length} tier(s). Manage it in the rollouts card above.`}>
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
    <Button size="sm" onclick={() => openEdit(g)}>edit</Button>
    {#if !g.is_system}
      <Button size="sm" variant="danger" onclick={() => removeGroup(g)}>delete</Button>
    {/if}
  </div>
  {#if groupErr[g.id]}
    <Alert tone="danger" class="mt-1 text-left" onDismiss={() => (groupErr[g.id] = "")}>{groupErr[g.id]}</Alert>
  {/if}
{/snippet}

<!-- ---- version-history table cells (group dialog) --------------------------- -->
{#snippet historyVersionCell(h: ConfigVersionOut)}
  <span class="inline-flex items-center gap-1 tabular-nums">
    v{h.version}
    {#if h.version === dialog?.currentVersion}<Badge tone="ok">current</Badge>{/if}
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
      aria-expanded={historyOpenSeq === h.seq}
      aria-controls={historyOpenSeq === h.seq ? historyJsonId(h.seq) : undefined}
      data-json-for={h.seq}
      onclick={() => toggleHistoryJson(h)}>
      {historyOpenSeq === h.seq ? "hide" : "view JSON"}
    </Button>
    {#if h.version !== dialog?.currentVersion}
      <Button
        size="sm"
        disabled={dialogBusy}
        title="Copy this snapshot forward as a new version and publish it immediately."
        onclick={() => restoreVersion(h)}>restore this version</Button>
    {/if}
  </div>
{/snippet}

<div class="mt-4">
  <div class="flex items-center gap-3">
    <h2 class="text-lg font-semibold">Agents</h2>
    <span class="text-xs text-muted">distributed fleet</span>
    <div class="grow"></div>
    <Button size="sm" onclick={refresh}>Refresh</Button>
  </div>

  {#if !loaded && loadError}
    <!-- The first load failed: nothing on this page is trustworthy yet. -->
    <StateBlock state="error" message={loadError} onRetry={refresh} />
  {:else}
  {#if loadError}
    <!-- A later refresh failed: the data below is the last good copy. -->
    <Alert tone="danger" class="mt-3" onDismiss={() => (loadError = "")}>{loadError}</Alert>
  {/if}

  <!-- Status header: fleet count tiles (auto-refresh ~15s) -->
  <div class="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
    <div class="rounded-panel border border-border p-3">
      <div class="flex items-center gap-2 text-xs text-muted">
        <span class="h-2 w-2 rounded-full bg-ok"></span>Connected
      </div>
      <div class="mt-1 text-3xl font-bold tabular-nums text-ok">{summary?.connected ?? "—"}</div>
    </div>
    <div class="rounded-panel border border-border p-3">
      <div class="flex items-center gap-2 text-xs text-muted">
        <span class="h-2 w-2 rounded-full bg-muted"></span>Disconnected
      </div>
      <div class="mt-1 text-3xl font-bold tabular-nums text-muted">{summary?.disconnected ?? "—"}</div>
    </div>
    <div class="rounded-panel border border-border p-3">
      <div class="flex items-center gap-2 text-xs text-muted">
        <span class="h-2 w-2 rounded-full bg-warn"></span>Pending
      </div>
      <div class="mt-1 text-3xl font-bold tabular-nums text-warn">{summary?.pending ?? "—"}</div>
    </div>
    <div class="rounded-panel border border-border p-3">
      <div class="flex items-center gap-2 text-xs text-muted">
        <span class="h-2 w-2 rounded-full bg-danger"></span>Revoked
      </div>
      <div class="mt-1 text-3xl font-bold tabular-nums text-danger">{summary?.revoked ?? "—"}</div>
    </div>
  </div>
  {#if summary}
    <p class="mt-1 text-xs text-muted">{summary.total} agent(s) total.</p>
  {/if}

  <!-- Per-agent detail panel: what this agent can DO (its advertised capability
       + host-tool matrix) versus what its effective policy asks of it, and —
       the point of the whole surface — the settings it will therefore ignore.
       Rendered below the agents table, keyed by the expanded row. -->
  {#snippet agentDetail(a: AgentOut)}
    {@const caps = capsOf(a)}
    {#snippet toolNameCell(t: AgentAboutTool)}
      {#if t.url}
        <a class="text-accent-text underline" href={t.url} target="_blank" rel="noreferrer noopener">{t.name}</a>
      {:else}
        <span>{t.name}</span>
      {/if}
      <div class="text-muted">{orUnknown(t.purpose, "purpose not published")}</div>
    {/snippet}
    {#snippet toolVersionCell(t: AgentAboutTool)}
      {@const cell = agentToolCell(t)}
      <span class={ABOUT_TONE_CLASS[cell.tone]} title={cell.hint}>{cell.text}</span>
    {/snippet}
    {#snippet toolPathCellView(t: AgentAboutTool)}
      {@const path = toolPathCell(t)}
      <span class="break-all font-mono {ABOUT_TONE_CLASS[path.tone]}" title={path.hint}>{path.text}</span>
    {/snippet}
    {#snippet toolStatusCell(t: AgentAboutTool)}
      <!-- The chip comes from ./hostTools, the SAME helper the capability row
           uses: one verdict vocabulary, one set of tooltips, no third opinion
           invented here. -->
      {@const chip = toolChip(t.name, caps, a.tool_verdicts, toolMinimums)}
      <span title={chip.title}><Badge tone={TOOL_CHIP_TONE[chip.tone]}>{t.verdict}{t.verdict === "outdated" ? " ⚠" : ""}</Badge></span>
    {/snippet}
    {#snippet modulePathCell(m: AgentAboutModule)}
      <a class="break-all font-mono text-accent-text underline" href={m.url} target="_blank" rel="noreferrer noopener">{m.path}</a>
    {/snippet}
    {#snippet cmdKindCell(r: CommandRow)}
      <span class="font-medium">{r.kind}</span>
    {/snippet}
    {#snippet cmdStateCell(r: CommandRow)}
      <Badge tone={r.tone}>{r.state}</Badge>
    {/snippet}
    {#snippet cmdCreatedCell(r: CommandRow)}
      <span class="text-muted">{r.created}</span>
    {/snippet}
    {#snippet cmdFinishedCell(r: CommandRow)}
      <span class="text-muted">{r.finished}</span>
    {/snippet}
    {#snippet cmdReasonCell(r: CommandRow)}
      <span class="break-words {r.tone === 'danger' ? 'text-danger' : 'text-muted'}">{r.reason}</span>
    {/snippet}
    {#snippet cmdActionsCell(r: CommandRow)}
      {#if r.cancellable}
        <Button
          size="sm"
          variant="ghost"
          disabled={!!cmdCancelling[r.id]}
          onclick={() => cancelCommand(a, r)}>{cmdCancelling[r.id] ? "Cancelling…" : "Cancel"}</Button>
      {/if}
      {#if cmdCancelErr[r.id]}
        <Alert tone="danger" class="mt-1 text-left" onDismiss={() => (cmdCancelErr[r.id] = "")}>{cmdCancelErr[r.id]}</Alert>
      {/if}
    {/snippet}
    {#snippet moduleVersionCell(m: AgentAboutModule)}
      <span class="font-mono text-muted">{orUnknown(m.version, "version unknown")}</span>
    {/snippet}

    <div class="flex flex-col gap-3 rounded-control border border-border p-3 text-xs">
      <!-- Capability advertisement -->
      <div class="flex flex-wrap items-center gap-2">
        <span class="font-medium text-muted">Capabilities</span>
        {#if caps === null}
          <span class="text-muted">
            Not reported yet — an agent advertises its capabilities on its command
            poll (about a minute after it starts).
          </span>
        {:else}
          {#if caps.extract === true}
            <span title="This agent runs the content-extraction pass locally and ships the result with its replication events. Central never opens a file on an agent host.">
              <Badge tone="ok">extraction{caps.extract_schema ? ` · schema ${caps.extract_schema}` : ""}</Badge>
            </span>
          {:else}
            <span title="This agent advertises no extraction pass — extraction is unavailable on the host. Its items carry identity only (path/size/mtime/hashes).">
              <Badge>no extraction</Badge>
            </span>
          {/if}
          {#each CAPABILITY_TOOLS as tool (tool)}
            <!-- The chip carries a VERDICT, not just presence (2026-08-11).
                 "present" and "present and good enough" are different answers:
                 a tesseract 4.1.1 and a 5.3.4 used to render as the same green
                 chip, and the version alone did not help anyone who does not
                 carry upstream's release history in their head. Central judges
                 (`tool_verdicts`), ./hostTools turns that into a tone + tooltip,
                 and `unknown` is styled like neither good nor bad news because
                 an ffmpeg git build is usually the newest one in the fleet. -->
            {@const chip = toolChip(tool, caps, a.tool_verdicts, toolMinimums)}
            <!-- The version stays INLINE rather than tooltip-only: it is the
                 fact an operator compares across rows. -->
            <span title={chip.title}>
              <Badge tone={TOOL_CHIP_TONE[chip.tone]}>{chip.label}{chip.verdict === "outdated" ? " ⚠" : ""}</Badge>
            </span>
          {/each}
          {#if caps.formats?.length}
            <span class="text-muted">formats:</span>
            {#each caps.formats as f (f)}
              <Badge>{f}</Badge>
            {/each}
          {/if}
        {/if}
      </div>

      <!-- Health snapshot: the same lines the Online column's tooltip carries,
           shown in full here so they are readable without hovering. -->
      <div class="border-t border-border pt-2">
        <span class="font-medium text-muted">Health</span>
        <ul class="mt-1 flex flex-col gap-0.5 text-muted">
          {#each healthTitle(a).split("\n") as line, i (i)}
            <li>{line}</li>
          {/each}
        </ul>
      </div>

      <!-- Configuration-group membership. A FULL-REPLACE editor: tick the
           groups this agent should be in and save once. Global is shown ticked
           and disabled because membership in it is implicit — there are no join
           rows for it and the endpoint 400s if its id is submitted. -->
      <div class="border-t border-border pt-2">
        <div class="flex flex-wrap items-center gap-2">
          <span class="font-medium text-muted">Configuration groups</span>
          <span class="text-muted">
            applied in priority order, lowest first — the last group to set a key wins it
          </span>
        </div>
        <div class="mt-1.5 flex flex-wrap gap-2">
          {#each groups as g (g.id)}
            <Checkbox
              size="sm"
              class="rounded-control border border-border px-2 py-1"
              label={g.name}
              description={g.is_system ? `p${g.priority} · always` : `p${g.priority}`}
              title={g.is_system
                ? "The permanent Global group. Every agent is a member and it always applies first, so it is the fleet-wide baseline every other group overrides. It cannot be left."
                : `Priority ${g.priority} — a higher priority applies later and wins any key it sets. ${g.member_count} member agent(s).`}
              checked={g.is_system || memberIds(a).includes(g.id)}
              disabled={g.is_system || savingMembers[a.id] || a.status === "revoked"}
              onchange={(e) => toggleMembership(a, g.id, e.currentTarget.checked)} />
          {/each}
        </div>
        {#if membersDirty(a)}
          <div class="mt-1.5 flex items-center gap-2">
            <Button size="sm" variant="primary" disabled={savingMembers[a.id]} onclick={() => saveMembership(a)}>
              {savingMembers[a.id] ? "Saving…" : "Save membership"}
            </Button>
            <Button size="sm" variant="ghost" onclick={() => delete memberDraft[a.id]}>discard</Button>
          </div>
        {/if}
        {#if memberErr[a.id]}
          <Alert tone="danger" class="mt-1.5" onDismiss={() => (memberErr[a.id] = "")}>{memberErr[a.id]}</Alert>
        {/if}
      </div>

      <!-- Effective extraction policy + the ignored-settings verdict -->
      <div class="border-t border-border pt-2">
        <span class="font-medium text-muted">Effective content-extraction settings</span>
        {#if effLoading[a.id]}
          <StateBlock state="loading" compact message="Loading the effective configuration…" />
        {:else if effError[a.id]}
          <StateBlock
            state="error"
            compact
            message="Could not load the effective configuration: {effError[a.id]}"
            onRetry={() => loadEffective(a.id)} />
        {:else if effective[a.id]}
          {@const eff = effective[a.id]}
          {@const merged = policyOf(eff)}
          {@const ignored = ignoredPolicySettings(merged, caps)}
          <div class="mt-1 flex flex-wrap gap-x-5 gap-y-1">
            {#each EXTRACTION_FIELDS as f (f.key)}
              <span class="text-muted">
                <code class="font-mono text-2xs">{f.key}</code>
                <b class="text-fg">{fmtPolicyValue(merged[f.key])}</b>
                <span>({provenanceFor(eff.provenance, eff.groups, "policy", f.key)})</span>
              </span>
            {/each}
          </div>
          {#if ignored.length}
            <div class="mt-2 flex flex-wrap items-center gap-2">
              <span class="text-muted">This agent will ignore:</span>
              {#each ignored as ig (ig.key)}
                <span title={`${ig.key} is set in this agent's effective configuration, but ${ig.reason}. The agent logs the ignored setting once and carries on.`}>
                  <Badge tone="warn">{ig.key} — {ig.reason}</Badge>
                </span>
              {/each}
            </div>
          {:else if caps !== null}
            <p class="mt-2 text-ok">
              Nothing in this agent's effective configuration is beyond what it advertises.
            </p>
          {/if}
        {/if}
      </div>

      <!-- The FULL effective configuration: every merged key with the group and
           version that supplied it. Opt-in inside an already-expanded panel —
           ~40 keys with badges is a wall, and the extraction summary above
           answers the common question on its own. -->
      {#if effective[a.id]}
        {@const eff = effective[a.id]}
        <div class="border-t border-border pt-2">
          <div class="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              variant="ghost"
              aria-expanded={!!effFull[a.id]}
              title="Every key of the document this agent receives on its next poll, after all of its groups have been merged — with the group and version each value came from."
              onclick={() => (effFull[a.id] = !effFull[a.id])}>
              <span aria-hidden="true">{effFull[a.id] ? "▾" : "▸"}</span> Effective configuration
            </Button>
            <span class="text-muted" title="The delivered generation: max(version seq) across the group snapshots that composed this document. The agent echoes it back on its next poll.">
              generation <b class="tabular-nums text-fg">{eff.generation}</b>
            </span>
            {#if eff.confirmed_generation !== eff.generation}
              <span title={`This agent last confirmed generation ${eff.confirmed_generation ?? "none"}. A poll (~1 min) or an offline agent explains a brief lag; a persistent one means it is not reaching central.`}>
                <Badge tone="warn">agent has not confirmed latest (at {eff.confirmed_generation ?? "none"})</Badge>
              </span>
            {:else}
              <span title="The agent has echoed back this exact generation, so what is shown below is what it is running.">
                <Badge tone="ok">confirmed</Badge>
              </span>
            {/if}
            <span class="font-mono text-muted" title="First 12 hex of the sha256 over the canonical document — the same hash that rides the delivery ETag.">{eff.hash}</span>
          </div>

          {#if effFull[a.id]}
            <!-- Computed ONCE for the whole report: the verdict walks the tool
                 matrix, and re-deriving it per field would run it ~30 times. -->
            {@const merged = policyOf(eff)}
            {@const ignoredKeys = new Set(
              ignoredPolicySettings(merged, caps).map((ig) => ig.key),
            )}
            <!-- Contributing layers, in merge order. Naming them (and their
                 versions) is what makes a surprising value traceable. -->
            <div class="mt-1.5 flex flex-wrap items-center gap-1.5">
              <span class="text-muted">Layers:</span>
              {#each eff.groups as g, i (g.id)}
                {#if i > 0}<span class="text-muted" aria-hidden="true">→</span>{/if}
                <span title={`Priority ${g.priority}, version ${g.version_used}${g.via_rollout ? " — delivered by a phased rollout this agent's bucket is covered by, so other members of the same group may still be on the previous version" : ""}.`}>
                  <Badge>{g.name} v{g.version_used}{g.via_rollout ? " · rollout" : ""}</Badge>
                </span>
              {/each}
            </div>

            {#each POLICY_SECTIONS as section (section.id)}
              {@const fields = POLICY_FIELDS.filter((f) => f.section === section.id)}
              <div class="mt-2">
                <span class="font-medium text-muted">{section.label}</span>
                <div class="mt-1 grid gap-x-4 gap-y-1 md:grid-cols-2">
                  {#each fields as f (f.key)}
                    <div class="flex flex-wrap items-baseline gap-1.5">
                      <code class="font-mono text-2xs text-muted">{f.key}</code>
                      <b class="break-all text-fg">{fmtPolicyValue(merged[f.key])}</b>
                      <span title="The group version that supplied this value. 'built-in default' means no group sets the key, so the agent's own default applies.">
                        <Badge>{provenanceFor(eff.provenance, eff.groups, "policy", f.key)}</Badge>
                      </span>
                      {#if ignoredKeys.has(f.key)}
                        {@render notEnforced(`This agent cannot honour ${f.key} — see the ignored-settings chips above.`)}
                      {/if}
                    </div>
                  {/each}
                </div>
              </div>
            {/each}

            {#if extraPolicyKeys(eff).length}
              <div class="mt-2">
                <span class="font-medium text-muted">Other delivered keys</span>
                <span class="text-muted"> — set by a group but not modelled by this console</span>
                <div class="mt-1 grid gap-x-4 gap-y-1 md:grid-cols-2">
                  {#each extraPolicyKeys(eff) as key (key)}
                    <div class="flex flex-wrap items-baseline gap-1.5">
                      <code class="font-mono text-2xs text-muted">{key}</code>
                      <b class="break-all text-fg">{fmtPolicyValue(merged[key])}</b>
                      <Badge>{provenanceFor(eff.provenance, eff.groups, "policy", key)}</Badge>
                    </div>
                  {/each}
                </div>
              </div>
            {/if}

            <!-- The settings half, delivered under the document's `group` key. -->
            <div class="mt-2">
              <span class="font-medium text-muted">Group settings</span>
              <span class="text-muted"> — delivered under <code class="font-mono">group</code></span>
              {#if Object.keys(settingsOf(eff)).length === 0}
                <p class="mt-1 text-muted">No group supplies any settings — the agent uses its own configuration.</p>
              {:else}
                <div class="mt-1 grid gap-x-4 gap-y-1 md:grid-cols-2">
                  {#each Object.entries(settingsOf(eff)) as [key, value] (key)}
                    <div class="flex flex-wrap items-baseline gap-1.5">
                      <code class="font-mono text-2xs text-muted">{key}</code>
                      <b class="break-all text-fg">{fmtPolicyValue(value)}</b>
                      <Badge>{provenanceFor(eff.provenance, eff.groups, "settings", key)}</Badge>
                    </div>
                  {/each}
                </div>
              {/if}
            </div>
          {/if}
        </div>
      {/if}

      <!-- Hash-migration knobs (QH-T6). Advanced by placement, not by a fold:
           three small number boxes that only matter if the operator is doing
           the opt-in wide backfill, sitting next to the row action they modify.
           Left blank they are absent from the request and the defect band
           applies, which is what the overwhelming majority of runs want. -->
      <div class="border-t border-border pt-2">
        <div class="flex flex-wrap items-end gap-3">
          <span
            class="font-medium text-muted"
            title="Bounds for this agent's 're-hash' action. The default is the defect band — files between 65,537 and 131,072 bytes, the only sizes the pre-2026-07-18 hasher got wrong. A file of 65,536 bytes or less was already hashed in full and is correct; above 131,072 bytes the hash was sampled then and is sampled now, so neither is worth re-reading.">
            Re-hash band
          </span>
          <Field label="min" class="w-28">
            <Input
              size="sm"
              type="number"
              min="1"
              max="131072"
              placeholder="65537"
              bind:value={
                () => bandOf(a.id).min,
                (v) => (rehashBand[a.id] = { ...bandOf(a.id), min: String(v ?? "") })
              } />
          </Field>
          <Field label="max" class="w-28">
            <Input
              size="sm"
              type="number"
              min="1"
              max="131072"
              placeholder="131072"
              bind:value={
                () => bandOf(a.id).max,
                (v) => (rehashBand[a.id] = { ...bandOf(a.id), max: String(v ?? "") })
              } />
          </Field>
          <Field label="max files" class="w-28">
            <Input
              size="sm"
              type="number"
              min="1"
              placeholder="all"
              title="Stop after this many candidate files and leave the cursor there; the next run resumes from it. Leave blank to sweep the whole band in one command."
              bind:value={
                () => bandOf(a.id).items,
                (v) => (rehashBand[a.id] = { ...bandOf(a.id), items: String(v ?? "") })
              } />
          </Field>
        </div>
        <p class="mt-1 text-2xs text-muted">
          Widening the floor to 1 runs the separate small-file content-hash
          backfill instead — roughly ten times the reads, for exact identity on
          files that were never mis-hashed. Not the default for that reason.
        </p>
      </div>

      <!-- Command history (I21): what the row actions queued and what became of
           them. Newest first, re-read on every poll while the row is open. -->
      <div class="border-t border-border pt-2">
        <span class="font-medium text-muted">Command history</span>
        <span class="text-muted">
          — commands queued for this agent, newest first. A queued command runs at
          the agent's next check-in and can be cancelled until then.
        </span>
        <DataTable
          class="mt-1"
          caption="Command history of {a.name}"
          captionHidden
          columns={[
            { key: "kind", label: "Command", cell: cmdKindCell },
            { key: "state", label: "State", cell: cmdStateCell },
            { key: "created", label: "Queued", cell: cmdCreatedCell },
            { key: "finished", label: "Finished", cell: cmdFinishedCell },
            { key: "reason", label: "Failure reason", cell: cmdReasonCell },
            { key: "actions", label: "Actions", align: "right", cell: cmdActionsCell },
          ]}
          rows={(cmdHistory[a.id] ?? []).map(commandRow)}
          rowKey={(r) => r.id}
          loading={!!cmdLoading[a.id]}
          error={cmdError[a.id] || null}
          onRetry={() => refreshCommands(a.id)}
          emptyMessage="No commands have been queued for this agent." />
        {#if cmdMore[a.id]}
          <Button
            size="sm"
            variant="ghost"
            class="mt-1"
            disabled={!!cmdOlderBusy[a.id]}
            onclick={() => olderCommands(a.id)}>{cmdOlderBusy[a.id] ? "Loading…" : "Show older commands"}</Button>
        {/if}
      </div>

      <!-- About / versions: what this agent IS, as opposed to what it can do.
           A third opt-in disclosure for the same reason as the one above — it
           is long, and it answers a deliberate investigation ("which exiftool
           is actually on that box, and how old is it") rather than the
           at-a-glance question the chips at the top already answer. -->
      <div class="border-t border-border pt-2">
        <div class="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            variant="ghost"
            aria-expanded={!!aboutOpen[a.id]}
            title="This agent's build stack, its Go module dependencies, and its host tools with version, resolved path and how each measures up to the recommended minimum. All self-reported on its command poll — central never queries an agent."
            onclick={() => toggleAbout(a)}>
            <span aria-hidden="true">{aboutOpen[a.id] ? "▾" : "▸"}</span> About / versions
          </Button>
          {#if about[a.id]}
            <Button
              size="sm"
              variant="ghost"
              title="Copy the whole report as a Markdown table — paste it straight into a bug report."
              onclick={() => copyAbout(a)}>Copy as Markdown</Button>
            {#if aboutCopied === a.id}
              <span class="text-2xs text-accent-text" role="status">copied</span>
            {/if}
          {/if}
        </div>

        {#if aboutOpen[a.id]}
          {#if aboutLoading[a.id]}
            <StateBlock state="loading" compact message="Loading this agent's About report…" />
          {:else if aboutError[a.id]}
            <StateBlock
              state="error"
              compact
              message="Could not load this agent's About report: {aboutError[a.id]}"
              onRetry={() => loadAbout(a)} />
          {:else if about[a.id]}
            {@const rep = about[a.id]}
            {@const mods = modulesSummary(rep)}
            {#if !rep.reported}
              <!-- Not an error and not zeros: an enrolled agent that has not
                   polled yet genuinely has nothing to report, and saying so is
                   a different statement from "everything is absent". -->
              <p class="mt-1 text-muted">
                This agent has never sent a capability advertisement — it has not polled
                yet (a fresh enrollment). Nothing below is missing; there is nothing yet
                to report.
              </p>
            {/if}

            <!-- Build stack -->
            <div class="mt-2 grid gap-x-6 gap-y-1 md:grid-cols-2">
              {#each buildRows(rep) as row (row.label)}
                <div class="flex flex-wrap items-baseline gap-1.5" title={row.hint}>
                  <span class="text-muted">{row.label}</span>
                  <b class="break-all font-mono text-2xs text-fg">{row.value}</b>
                </div>
              {/each}
            </div>

            <!-- Hash migration (QH-T6). Sits directly under the build stack
                 rather than in a fold: it is ONE line, it is the only place this
                 fact exists (central cannot derive an agent's hash provenance
                 from the catalogue — it holds none for agent-owned rows), and
                 "has this box been migrated" is a question an operator arrives
                 with rather than one they discover. -->
            {@const rehash = rehashCell(rep)}
            <div class="mt-3 flex flex-wrap items-baseline gap-1.5">
              <span
                class="text-muted"
                title="The 2026-07-18 fix corrected a defect where a file between 64 KiB and 128 KiB had only its first 64 KiB hashed, so different files with matching headers looked like duplicates. Stored hashes were NOT corrected by that fix: this agent's scan re-hashes a file only when its size or modification time changes, so a stable file in that band keeps its wrong hash until this migration runs.">
                Hash migration
              </span>
              <b class={ABOUT_TONE_CLASS[rehash.tone]} title={rehash.hint}>{rehash.text}</b>
              {#if rep.rehash?.fp}
                <span
                  class="font-mono text-2xs text-muted"
                  title="The scheme and size band this cursor belongs to. A repeat sweep at the same fingerprint short-circuits; changing the band, or a future change to the hashing itself, invalidates it and re-sweeps.">{rep.rehash.fp}</span>
              {/if}
            </div>

            <!-- Host tools: version · location · verdict. The three things the
                 boolean matrix above cannot say. -->
            <div class="mt-3">
              <span class="font-medium text-muted">Host tools on this agent</span>
              <span class="text-muted">
                — the resolved path is which copy the agent will actually run; the agent
                only ever resolves tools from machine-wide, admin-writable locations
              </span>
              <DataTable
                class="mt-1"
                caption="Host tools on {a.name}"
                captionHidden
                columns={[
                  { key: "name", label: "Tool", cell: toolNameCell },
                  { key: "version", label: "Version", cell: toolVersionCell },
                  { key: "path", label: "Location", cell: toolPathCellView },
                  { key: "verdict", label: "Status", cell: toolStatusCell },
                ]}
                rows={rep.host_tools}
                rowKey={(t) => t.name}
                emptyMessage="Not reported. The agent sends its host tools with its capability advertisement on its next poll." />
            </div>

            <!-- Go modules: collapsed by default (it is ~120 rows), and when the
                 agent trimmed it to fit its poll budget the row SAYS SO rather
                 than rendering an empty table that reads as "no dependencies". -->
            <div class="mt-3">
              <div class="flex flex-wrap items-center gap-2">
                <Button
                  size="sm"
                  variant="ghost"
                  aria-expanded={!!modulesOpen[a.id]}
                  disabled={!rep.modules?.length}
                  title="Every Go module linked into this agent binary. A Go binary is statically linked, so this list IS what is running — not a manifest of what was requested."
                  onclick={() => (modulesOpen[a.id] = !modulesOpen[a.id])}>
                  <span aria-hidden="true">{modulesOpen[a.id] ? "▾" : "▸"}</span> Go modules
                </Button>
                <span class={ABOUT_TONE_CLASS[mods.tone]} title={mods.hint}>{mods.text}</span>
              </div>
              {#if modulesOpen[a.id] && rep.modules?.length}
                <ScrollRegion label="Go modules of {a.name}" class="mt-1 max-h-80">
                  <DataTable
                    caption="Go modules of {a.name}"
                    captionHidden
                    columns={[
                      { key: "path", label: "Module", cell: modulePathCell },
                      { key: "version", label: "Version", cell: moduleVersionCell },
                    ]}
                    rows={rep.modules}
                    rowKey={(m) => m.path} />
                </ScrollRegion>
              {/if}
            </div>
          {/if}
        {/if}
      </div>
    </div>
  {/snippet}

  <!-- Registered agents renders at the BOTTOM of the page (below enrollment +
       config groups): in a big fleet it is the longest element, and it pages
       server-side (AGENTS_PAGE per window) so thousands of agents never land
       in one response. Defined as a snippet here, rendered at the end. -->
  {#snippet registeredAgents()}
    <h3 class="mt-8 font-medium">Registered agents</h3>
    <p class="mt-1 text-xs text-muted">
      Every agent is in the permanent <b>Global</b> group plus any configuration
      groups you add it to. They layer in priority order — the lowest priority
      applies first and the last group to set a key wins it — so a value shown in
      one group is not necessarily the value an agent receives. Open a row's
      <b>details</b> to change its membership and to read its merged, per-key
      effective configuration. Changes land on the agent's next poll.
    </p>
    <DataTable
      class="mt-2"
      caption="Registered agents"
      captionHidden
      columns={[
        { key: "name", label: "Name", cell: agentNameCell },
        { key: "hostname", label: "Hostname", cell: agentHostCell },
        { key: "platform", label: "Platform", cell: agentPlatformCell },
        { key: "status", label: "Status", cell: agentStatusCell },
        { key: "online", label: "Online", cell: agentOnlineCell },
        { key: "groups", label: "Config groups", cell: agentGroupsCell },
        { key: "agent_version", label: "Version", cell: agentVersionCell },
        { key: "actions", label: "Actions", align: "right", cell: agentActionsCell },
      ]}
      rows={agents}
      rowKey={(a) => a.id}
      loading={!loaded}
      emptyMessage="No agents registered. Enrol an agent to see it here." />
    {#if agentsTotal > 0}
      <!-- The Config groups column's legend (it used to be a header tooltip). -->
      <p class="mt-2 text-xs text-muted">
        <b>Config groups</b> lists the configuration groups each agent belongs to,
        in merge order (lowest priority first). Global is implicit on every agent
        and is not listed. Edit membership in the row's details panel — an agent
        can be in any number of groups and they layer per key.
      </p>
      <div class="mt-2 flex flex-wrap items-center gap-3 text-xs text-muted">
        <span>
          {agentsOffset + 1}–{Math.min(agentsOffset + AGENTS_PAGE, agentsTotal)} of {agentsTotal}
        </span>
        <Button size="sm" onclick={() => agentsPage(-1)} disabled={agentsOffset === 0}>Prev</Button>
        <Button size="sm" onclick={() => agentsPage(1)} disabled={agentsOffset + AGENTS_PAGE >= agentsTotal}>Next</Button>
      </div>
    {/if}
    {#each agents as a (a.id)}
      {#if expanded === a.id}
        <section id={detailsId(a.id)} aria-labelledby="{detailsId(a.id)}-heading" class="mt-3">
          <div class="mb-2 flex items-center gap-2">
            <h4 id="{detailsId(a.id)}-heading" tabindex="-1" class="text-sm font-semibold">Details — {a.name}</h4>
            <span class="grow"></span>
            <Button size="sm" variant="ghost" onclick={() => hideDetail(a)}>Hide</Button>
          </div>
          {@render agentDetail(a)}
        </section>
      {/if}
    {/each}
  {/snippet}

  <!-- Enrollment & installer card -->
  <div class="mt-8 rounded-panel border border-border p-4">
    <h3 class="font-medium">Enrollment &amp; installer</h3>
    <p class="mt-1 text-xs text-muted">
      Mint a single-use, short-lived enrollment token — or generate a full installer
      sidecar (<code class="font-mono">filearr-agent.json</code>) the console agent
      consumes directly. Tokens are shown once and never stored in the clear.
    </p>
    <p class="mt-2 text-xs text-muted"
      title="One script for the whole Windows agent lifecycle, pre-configured with this central's URL: on a machine without the agent it provisions (mints its own enrollment token via the API, installs the service, sets scan roots); on a machine with the agent it updates the binary and applies config changes (-ScanRoot, -MtlsUrl). Requires an elevated PowerShell. Updates and reconfiguration need no key. Provisioning on an authenticated central needs -ApiKey, and minting a token is admin-only: create a dedicated key that expires in a day for the install, revoke it afterwards, and never pass your own long-lived key on a command line (it lands in the shell history).">
      <b>Windows one-script lifecycle:</b>
      <code class="font-mono break-all select-all">irm {location.origin}/api/v1/agent-dist/manage-windows-agent.ps1 -OutFile manage-windows-agent.ps1</code>
      — then <code class="font-mono">.\manage-windows-agent.ps1 -ScanRoot D:\media</code> (elevated); the same script updates and reconfigures on later runs.
    </p>
    {#if plainHttp}
      <Alert tone="warn" live={false} class="mt-2 text-xs">
        This console is served over plain <code class="font-mono">http</code>, so the
        script above would travel unencrypted and unauthenticated into an elevated
        shell, and a provisioning key would cross the network in the clear. Fetch it
        from this central's <code class="font-mono">https</code> address instead.
      </Alert>
    {/if}

    <!-- Simple token mint -->
    <div class="mt-3 flex flex-wrap items-end gap-3">
      <fieldset
        title="The configuration groups the enrolling agent joins, by NAME (a token is minted before the agent exists, so there is nothing to assign ids to yet). Global is joined automatically — selecting nothing is a complete answer, not an unconfigured one. A name that no longer exists at enrollment time is skipped rather than failing the enrollment.">
        <legend class="text-xs font-medium text-fg">configuration groups (joined at enrollment)</legend>
        <div class="mt-1 flex flex-wrap gap-2 text-xs">
          {#each groups.filter((g) => !g.is_system) as g (g.id)}
            <Checkbox
              size="sm"
              class="rounded-control border border-border px-2 py-1"
              label={g.name}
              title={`Priority ${g.priority}. ${g.member_count} member agent(s) today.`}
              checked={newGroupNames.includes(g.name)}
              onchange={(e) => toggleMintGroup(g.name, e.currentTarget.checked)} />
          {:else}
            <span class="text-muted">No groups beyond Global — the agent enrolls into the fleet-wide baseline.</span>
          {/each}
        </div>
      </fieldset>
      <Field label="TTL (min, blank = default)" class="w-40">
        <Input
          type="number"
          min="1"
          placeholder="60"
          title="How long the minted token stays usable, in minutes. The token is single-use as well as short-lived: central consumes it on a successful enrollment. Range 1–1440. Blank uses the server default (60 minutes)."
          bind:value={newTtl} />
      </Field>
      <Button variant="primary" disabled={minting} onclick={mint}>Mint token</Button>
    </div>
    {#if mintErr}
      <Alert tone="danger" class="mt-2" onDismiss={() => (mintErr = "")}>{mintErr}</Alert>
    {/if}

    {#if minted}
      <Alert tone="warn" class="mt-2" title="Copy this token now — it will not be shown again.">
        <div class="mt-1 flex items-center gap-2">
          <code class="grow break-all font-mono text-xs">{minted.token}</code>
          <Button size="sm" onclick={copyMinted}>{mintedCopied ? "Copied" : "Copy"}</Button>
        </div>
        <p class="mt-1 text-xs">Expires {fmt(minted.expires_at)}</p>
      </Alert>
    {/if}

    <!-- Installer sidecar generator -->
    <div class="mt-5 border-t border-border pt-4">
      <h4 class="text-sm font-medium">Generate installer sidecar</h4>
      <div class="mt-2 flex flex-wrap items-end gap-3">
        <Field label="agent name (optional)" class="w-56">
          <Input
            title="Writes agent_name into the sidecar — the friendly name this agent shows under in the fleet table. Left blank, the agent uses the device's own hostname."
            placeholder="(auto from hostname)"
            bind:value={insName} />
        </Field>
        <fieldset
          title="Records these configuration groups on the enrollment token (and as config_group_names in the sidecar), so the agent joins them at enrollment instead of needing an assignment afterwards. Global is implicit.">
          <legend class="text-xs font-medium text-fg">configuration groups</legend>
          <div class="mt-1 flex flex-wrap gap-2 text-xs">
            {#each groups.filter((g) => !g.is_system) as g (g.id)}
              <Checkbox
                size="sm"
                class="rounded-control border border-border px-2 py-1"
                label={g.name}
                title={`Priority ${g.priority}. ${g.member_count} member agent(s) today.`}
                checked={insGroupIds.includes(g.id)}
                onchange={(e) => toggleInsGroup(g.id, e.currentTarget.checked)} />
            {:else}
              <span class="text-muted">Global only</span>
            {/each}
          </div>
        </fieldset>
        <Field label="log level" class="w-40">
          <Select
            title="Writes log_level into the sidecar. This is the ONE log-level setting a shipped agent actually reads (the per-group Log level below is stored but not yet enforced). The host can still override it with FILEARR_AGENT_LOG_LEVEL or -log-level; the sidecar is the lowest-precedence source. Takes effect at agent start. (default) leaves the key out, so the agent uses info."
            bind:value={insLogLevel}>
            <option value="">(default)</option>
            {#each AGENT_LOG_LEVELS as lvl}
              <option value={lvl}>{lvl}</option>
            {/each}
          </Select>
        </Field>
        <Button variant="primary" disabled={issuing} onclick={issueInstaller}>Generate</Button>
      </div>
      {#if installerErr}
        <Alert tone="danger" class="mt-2" onDismiss={() => (installerErr = "")}>{installerErr}</Alert>
      {/if}

      {#if installer}
        <Alert tone="warn" class="mt-3">
          <div class="flex flex-wrap items-center gap-2">
            <p class="font-medium">Sidecar (<code class="font-mono">filearr-agent.json</code>) — contains a show-once token.</p>
            <span class="grow"></span>
            <span class="text-xs">Token expires {fmt(installer.expires_at)}</span>
          </div>
          <pre class="mt-2 max-h-64 overflow-auto rounded-control bg-surface p-2 font-mono text-xs text-fg">{sidecarJson}</pre>
          <div class="mt-2 flex flex-wrap gap-2">
            <Button size="sm" onclick={copySidecar}>{sidecarCopied ? "Copied" : "Copy JSON"}</Button>
            <Button size="sm" variant="primary" onclick={downloadSidecar}>Download filearr-agent.json</Button>
          </div>

          <div class="mt-3">
            <p class="text-xs font-medium">Install one-liners</p>
            {#each [["windows", "Windows"], ["linux", "Linux"], ["macos", "macOS"]] as [os, label]}
              <div class="mt-1.5">
                <div class="flex items-center gap-2">
                  <span class="w-16 text-xs">{label}</span>
                  <Button size="sm" aria-label="Copy the {label} one-liner" onclick={() => copyHint(os as "windows" | "linux" | "macos")}>
                    {hintCopied === os ? "Copied" : "Copy"}
                  </Button>
                </div>
                <pre class="mt-1 overflow-auto rounded-control bg-surface p-2 font-mono text-2xs text-fg">{installer.install_hint[os as "windows" | "linux" | "macos"]}</pre>
              </div>
            {/each}
            <p class="mt-1 text-2xs">
              Replace <code class="font-mono">{"{agent_id}"}</code> / <code class="font-mono">{"{version}"}</code>
              from the fleet console after enrollment (the artifact path is agent-authenticated).
            </p>
          </div>
        </Alert>
      {/if}
    </div>

    <!-- Enrollment tokens -->
    <h4 class="mt-5 text-sm font-medium">Enrollment tokens</h4>
    <DataTable
      class="mt-1"
      caption="Enrollment tokens"
      captionHidden
      columns={[
        { key: "token_hash", label: "hash", cell: tokenHashCell },
        { key: "config_group_names", label: "config groups", cell: tokenGroupsCell },
        { key: "status", label: "status", cell: tokenStatusCell },
        { key: "expires_at", label: "expires", cell: tokenExpiresCell },
        { key: "actions", label: "Actions", align: "right", cell: tokenActionsCell },
      ]}
      rows={tokens}
      rowKey={(t) => t.token_hash}
      loading={!loaded}
      emptyMessage="No enrollment tokens. Mint one above to enrol an agent." />
  </div>

  <!-- Live rollouts. Only rendered when something is in flight: an empty card
       would be permanent furniture for a feature most fleets use rarely, and
       "no rollouts" is already the visible state of the groups table. -->
  <div class="mt-8 flex flex-wrap items-center gap-3">
    <Button
      title="Phase a NEW agent binary through the fleet in tiers (e.g. 10% now, 50% in an hour, everyone an hour later) instead of every agent taking it on its next poll. Uses the same stable agent-id buckets as configuration rollouts. auto_update, the update window and update_not_before still gate first; the per-agent update action still bypasses everything."
      onclick={openRelForm}>Phased release rollout…</Button>
    {#if offerableVersions.length}
      <span class="text-xs text-muted">central is currently offering: {offerableVersions.join(", ")}</span>
    {:else}
      <span class="text-xs text-muted">no agent is behind central's version right now</span>
    {/if}
  </div>
  {#if relFormOpen}
    <div class="mt-3 rounded-panel border border-border p-4">
      <div class="flex flex-wrap items-end gap-3">
        <Field label="version" class="w-56">
          <Input
            class="font-mono"
            list="offerable-versions"
            title="A version central can offer: its baked agent version (shown above) or an uploaded signed release. Anything else is refused."
            bind:value={relVersion} />
        </Field>
        <datalist id="offerable-versions">
          {#each offerableVersions as v (v)}<option value={v}></option>{/each}
        </datalist>
        <Field label="start at (optional)" class="w-56">
          <Input
            type="datetime-local"
            title="When the first tier activates. Blank starts at central's next minute tick. Interpreted in this browser's timezone and sent as UTC."
            bind:value={relStartsAt} />
        </Field>
      </div>
      {#each relTiers as t, i (i)}
        <div class="mt-2 flex flex-wrap items-end gap-2">
          <span class="pb-1.5 text-xs text-muted">Tier {i + 1}</span>
          <Field label="percent" class="w-24">
            <Input type="number" min="1" max="100" bind:value={t.percent} />
          </Field>
          <Field label="delay (minutes)" class="w-28">
            <Input type="number" min="0" bind:value={t.delay_minutes} />
          </Field>
          <Button size="sm" variant="ghost" aria-label="Remove tier {i + 1}" onclick={() => (relTiers = relTiers.filter((_, j) => j !== i))}>remove</Button>
          <span class="pb-1.5 text-2xs text-muted">≈ {tierEtaMinutes(relTiers, i)} min after start</span>
        </div>
      {/each}
      <div class="mt-3 flex flex-wrap items-center gap-3">
        <Button
          size="sm"
          disabled={relTiers.length >= MAX_ROLLOUT_TIERS}
          onclick={() => { const last = relTiers[relTiers.length - 1]; relTiers = [...relTiers, { percent: Math.min(100, (last?.percent ?? 0) + 25), delay_minutes: 60 }]; }}>+ add tier</Button>
        <div class="grow"></div>
        <Button variant="ghost" onclick={() => (relFormOpen = false)}>Cancel</Button>
        <Button
          variant="primary"
          disabled={relBusy || !!relTierError || !relVersion.trim()}
          onclick={submitRelRollout}>Start rollout</Button>
      </div>
      {#if relTierError}
        <!-- Live validation of the tier list; it clears as the tiers are fixed. -->
        <Alert tone="danger" class="mt-2">{relTierError}</Alert>
      {/if}
      {#if relErr}
        <Alert tone="danger" class="mt-2" onDismiss={() => (relErr = "")}>{relErr}</Alert>
      {/if}
    </div>
  {/if}

  {#if rolloutRows.length}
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
        rows={rolloutRows}
        rowKey={(row) => row.key} />
    </div>
  {/if}

  <!-- Configuration groups -->
  <div class="mt-8">
    <div class="flex items-center gap-3">
      <h3 class="font-medium">Configuration groups</h3>
      <span class="text-xs text-muted">layered per key, lowest priority first</span>
      <div class="grow"></div>
      <Button variant="primary" onclick={openCreate}>New group</Button>
    </div>
    <p class="mt-1 text-xs text-muted">
      Rows are listed in <b>merge order</b>: each group applies over the ones
      above it and wins only the keys it actually sets. <b>Global</b> is
      permanent, contains every agent and always applies first, so it is the
      fleet-wide baseline. Use the arrows to change a group's priority, and
      <b>edit</b> to change its settings, its policy keys, or to publish a change
      as a phased rollout.
    </p>

    <DataTable
      class="mt-2"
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
      rows={groups}
      rowKey={(g) => g.id}
      loading={!loaded}
      emptyMessage="No configuration groups yet. Create one with New group." />
    <!-- Legends for the Priority and Version columns (formerly header tooltips). -->
    <dl class="mt-2 grid gap-1 text-xs text-muted sm:grid-cols-[auto_1fr] sm:gap-x-3">
      <dt class="font-medium text-fg">Priority</dt>
      <dd>Merge rank. Lower applies FIRST, so a higher number wins any key both groups set. Ties are legal and break deterministically by name.</dd>
      <dt class="font-medium text-fg">Version</dt>
      <dd>The version uncovered agents receive. A phased rollout delivers a NEWER version to part of the fleet without changing this number until it completes.</dd>
    </dl>
  </div>

  {@render registeredAgents()}
  {/if}
</div>

<!-- A collapsible dialog section. Everything except General starts closed: the
     dialog now carries the whole group document (~40 fields across settings and
     policy) and an operator almost always came to change exactly one thing.
     A bespoke disclosure header (not a Button): full-width, two-line. -->
{#snippet sectionHead(id: string, label: string, blurb: string)}
  <button
    type="button"
    class="flex w-full items-baseline gap-2 rounded-control border border-border px-3 py-2 text-left hover:bg-surface-3"
    aria-expanded={!!openSections[id]}
    onclick={() => toggleSection(id)}>
    <span class="text-muted" aria-hidden="true">{openSections[id] ? "▾" : "▸"}</span>
    <span class="text-sm font-medium">{label}</span>
    <span class="text-xs text-muted">{blurb}</span>
  </button>
{/snippet}

<!-- Config-group create/edit dialog. State-driven: `dialog` holds the form.
     A successful save sets it to null, which closes without asking; every user
     dismissal (Escape, backdrop, ×, Cancel → close()) asks "Discard changes?"
     first while the form differs from what was opened. -->
<Modal open={!!dialog} onClose={() => (dialog = null)} dirty={dialogDirty} size="xl" title={dialogTitle}>
  {#snippet children()}
    {#if dialog}{@render groupDialogBody(dialog)}{/if}
  {/snippet}
  {#snippet footer({ close })}
    {#if dialog}
      {#if dialogError}
        <!-- Save, publish and restore errors: in the footer beside the buttons
             that raised them, which stay in view while the body scrolls. -->
        <Alert tone="danger" class="w-full" onDismiss={() => (dialogError = "")}>{dialogError}</Alert>
      {/if}
      {#if dialogConflict?.kind === "version"}
        <Alert tone="warn" class="w-full" onDismiss={() => (dialogConflict = null)}>
          <span class="inline-flex flex-wrap items-center gap-2">
            Changed by someone else{dialogConflict.latest !== null ? ` (now v${dialogConflict.latest})` : ""} — reload to see it; nothing was saved.
            <Button size="sm" disabled={dialogBusy} onclick={reloadDialogGroup}>Reload</Button>
          </span>
        </Alert>
      {:else if dialogConflict?.kind === "rollout"}
        <Alert tone="warn" class="w-full" onDismiss={() => (dialogConflict = null)}>
          <span class="inline-flex flex-wrap items-center gap-2">
            A rollout of version {dialogConflict.targetVersion ?? "?"} is {dialogConflict.status} for this group, so nothing was published.
            <Button size="sm" variant="danger" disabled={dialogBusy} onclick={() => supersedeAndPublish(conflictMode)}>Cancel rollout and publish</Button>
          </span>
        </Alert>
      {/if}
      {#if !historyView}{@render groupDialogFooter(dialog, close)}{/if}
    {/if}
  {/snippet}
</Modal>

{#snippet groupDialogBody(d: GroupForm)}
  {#if d.id !== null}
    <div class="mb-3 flex flex-wrap items-center gap-2">
      <span
        class="text-xs text-muted"
        title="The version uncovered members receive today. Every publish writes a NEW version — nothing is ever rewritten in place.">
        v{d.currentVersion}{d.latestVersion > d.currentVersion ? ` (v${d.latestVersion} published)` : ""} · {d.memberCount} member{d.memberCount === 1 ? "" : "s"}
      </span>
      {#if !historyView}
        <Button
          size="sm"
          variant="ghost"
          title="Past versions of this group's document, newest first — with a one-click restore that republishes an old snapshot as a new version."
          onclick={openHistory}>history</Button>
      {/if}
    </div>
  {/if}

  {#if dialogRollout}
    <Alert tone="warn" live={false} class="mb-3 text-xs">
      <b>A rollout of version {dialogRollout.target_version} is live</b>
      ({describeRollout(dialogRollout)}). A new version cannot be published
      beside it: Save is refused, then offers to cancel the rollout and publish
      (the agents it already covered fall back with everyone else). Name,
      description and priority edits are not blocked. To let it finish, manage
      it in the rollouts card.
    </Alert>
  {/if}

  {#if historyView}
    <!-- In-dialog history view. Deliberately a VIEW rather than a second
         modal: restoring re-seeds the form behind it, so stacking two
         dialogs would hide the thing that just changed. -->
    <div>
      <Button size="sm" variant="ghost" onclick={() => (historyView = false)}>← back to editing</Button>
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
          rows={historyRows}
          rowKey={(h) => h.seq}
          loading={historyLoading}
          error={historyError ? `Could not load the history: ${historyError}` : null}
          onRetry={openHistory}
          emptyMessage="No versions recorded for this group. Save a change to start its history." />
      {#if historyRows.length}
        <p class="mt-2 text-xs text-muted">
          <b>Generation</b> is the fleet-wide generation counter a snapshot advanced —
          the number an agent echoes back as its applied generation.
        </p>
      {/if}
      {#each historyRows as h (h.seq)}
        {#if historyOpenSeq === h.seq}
          <section id={historyJsonId(h.seq)} aria-labelledby="{historyJsonId(h.seq)}-heading" class="mt-2">
            <div class="flex items-center gap-2">
              <h4 id="{historyJsonId(h.seq)}-heading" tabindex="-1" class="text-xs font-semibold">Version {h.version} — settings and policy</h4>
              <span class="grow"></span>
              <Button size="sm" variant="ghost" onclick={() => hideHistoryJson(h)}>Hide</Button>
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
      {#if openSections.general}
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
      {#if openSections.delivery}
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
      {#if openSections.surface}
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
      {#if openSections.inventory}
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
            description={invForced
              ? "written: a field below is set"
              : d.invWrite
                ? "written even with everything off — switches inventory OFF for members a lower-priority group turns it on for"
                : "not written: this group says nothing about inventory, so a lower-priority group decides"}
            title="An inventory block overrides the inventory block of every lower-priority group for shared members, even one with inventory off. That is how a group switches inventory off. Set any field below and the block is written anyway; tick this to write it with everything at its default."
            disabled={invForced}
            checked={d.invWrite || invForced}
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

            {#if collectorEditor.mode === "loading"}
              <div title="Fetching GET /agents/inventory-collectors — the shipped catalogue plus every collector your enrolled agents advertise. Only requested when this dialog opens, because it is admin-only and costs a query over the agents table.">
                <StateBlock state="loading" compact message="Loading the collector catalogue…" />
              </div>
            {:else if collectorEditor.mode === "list"}
              <div class="mt-1 flex flex-col gap-1.5">
                {#each collectorEditor.choices as c (c.name)}
                  {@const st = collectorStanding(c)}
                  <!-- Raw <label> + checkbox, not Checkbox: the label carries
                       markup (the collector's id, a standing chip, platforms). -->
                  <label class="flex items-start gap-2 rounded-control border border-border p-2" title={st.note}>
                    <input type="checkbox" class="mt-1 size-4 shrink-0 accent-accent" checked={c.checked}
                      onchange={(e) => setCollector(c.name, e.currentTarget.checked)} />
                    <span class="min-w-0">
                      <span class="flex flex-wrap items-center gap-1.5">
                        <span class="text-sm text-fg">{c.label}</span>
                        <code class="font-mono text-2xs text-muted">{c.name}</code>
                        {#if st.kind === "active"}
                          <Badge>{c.advertisedBy} agent{c.advertisedBy === 1 ? "" : "s"}</Badge>
                        {:else if st.kind === "unmatched"}
                          <!-- Amber, not disabled: "nothing in your fleet reports
                               this" is a warning, never a prohibition — the host
                               that supports it may enroll tomorrow. -->
                          <Badge tone="warn">{st.chip}</Badge>
                        {:else}
                          <Badge tone="info">{st.chip}</Badge>
                        {/if}
                      </span>
                      <span class="mt-0.5 block text-xs text-muted">{c.description}</span>
                      {#if c.described}
                        <span class="mt-0.5 block text-2xs text-muted">{c.platforms.length ? c.platforms.join(" · ") : "platform not recorded"} — cost: {c.cost}</span>
                      {/if}
                    </span>
                  </label>
                {/each}
              </div>

              {#if preservedUnknownCollectors(collectorEditor).length}
                <p class="mt-1.5 text-2xs text-info"
                  title="These names are stored on this group but are neither described by this Filearr release nor advertised by any enrolled agent. They are kept exactly as stored and re-sent on save — dropping them would silently discard configuration. Untick one to actually remove it.">
                  Kept from this group's saved settings, unrecognised here:
                  <code class="font-mono">{preservedUnknownCollectors(collectorEditor).join(", ")}</code>
                </p>
              {/if}

              <!-- Escape hatch: the checkbox list must not be a cage. Naming a
                   collector for an agent build that has not rolled out yet is a
                   legitimate thing to want, and central stores free strings. -->
              <div class="mt-2 flex flex-wrap items-end gap-2">
                <Field label="Add another collector" error={collectorAddError || undefined} class="w-56">
                  <Input
                    size="sm"
                    class="font-mono"
                    title="Add a collector name that is neither in this release's catalogue nor advertised by any enrolled agent — for example when pre-configuring a group for an agent build you have not rolled out yet. Stored verbatim; an agent that does not implement it simply ignores it. Max 128 characters."
                    placeholder="other-collector"
                    bind:value={collectorAdd}
                    onkeydown={(e) => { if (e.key === "Enter") { e.preventDefault(); addCollector(); } }} />
                </Field>
                <Button
                  size="sm"
                  title="Add the typed name to the list as a ticked, unrecognised collector. Central never validates the vocabulary, so this always works; the name only does something on an agent build that implements it."
                  onclick={addCollector}>+ add another</Button>
              </div>
            {:else}
              <!-- Catalogue fetch failed. Falling back to the free-text field is
                   the honest degradation: an empty checkbox list would read as
                   "no collectors exist" and invite saving an emptied group. -->
              <Alert tone="warn" class="mt-1 text-xs">
                Could not load the collector list ({collectorEditor.reason}) — editing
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
                  onChange={(c) => { if (dialog) dialog.invScheduleCron = c ?? ""; }} />
              </div>
              <div class="mt-2 grid gap-2 sm:grid-cols-2">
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
              <div class="mt-2 grid gap-2 sm:grid-cols-2">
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
            aria-expanded={advancedOpen}
            onclick={() => (advancedOpen = !advancedOpen)}>
            <span aria-hidden="true">{advancedOpen ? "▾" : "▸"}</span> Advanced: permissions collector
            {d.permsConfigured ? "(configured)" : "(not configured)"}
          </Button>
          {#if advancedOpen}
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
      {#if openSections.selections}
        <div class="rounded-control border border-border p-3">
          <div class="flex items-center gap-2">
            <span class="text-sm font-medium">Scan selections</span>
            <span title="Agents on this group derive their scan roots from these selections: every policy poll rewrites the agent's scan.json root list (its local roots editor is locked while a group manages roots). A bare Windows drive such as D: means the drive root. Agent build 2026-08-18 or newer.">
              <Badge tone="ok">drives scan roots</Badge>
            </span>
            <div class="grow"></div>
            <Button size="sm" onclick={() => dialog && (dialog.selections = [...dialog.selections, emptySel()])}>+ add selection</Button>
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
                  onclick={() => dialog && (dialog.selections = dialog.selections.filter((_, j) => j !== i))}>remove</Button>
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
              <div class="mt-2 grid gap-3 sm:grid-cols-2">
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
        {#if openSections[`policy:${section.id}`]}
          <div class="rounded-control border border-border p-3">
            {#each sectionFields(section.id) as f (f.key)}
              {@const errId = `${uid}-policy-${f.key}-error`}
              {@const fieldErr = policyErrors[f.key]}
              {@const described = fieldErr ? errId : undefined}
              <div class="mt-3 grid gap-2 border-t border-border pt-3 first:mt-0 first:border-t-0 first:pt-0 md:grid-cols-[18rem_1fr]">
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
                        value={boolMode(f.key)}
                        onchange={(e) => setBoolMode(f.key, e.currentTarget.value)}>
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
                      onchange={(e) => setExplicit(f.key, e.currentTarget.checked)} />
                    {#if d.policyForm[f.key]?.set}
                      {#if f.kind === "int" && f.key === "scan_interval_seconds"}
                        <div class="mt-1 flex flex-wrap items-center gap-2">
                          <div class="w-48">
                            <Select
                              size="sm"
                              aria-label="{f.label} — common intervals"
                              title="Common intervals; pick custom to type the seconds."
                              value={intervalPresetValue(d.policyForm[f.key].value)}
                              onchange={(e) => { if (e.currentTarget.value !== "custom") setPolicyValue(f.key, e.currentTarget.value); }}>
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
                              oninput={(e) => setPolicyValue(f.key, e.currentTarget.value)} />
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
                            oninput={(e) => setPolicyValue(f.key, e.currentTarget.value)} />
                        </div>
                      {:else if f.kind === "cron"}
                        <div class="mt-1 max-w-xl">
                          <ScheduleField value={d.policyForm[f.key].value || null} offsetMinutes={0}
                            tzLabel="the agent's local time" dstNote={false}
                            onChange={(c) => setPolicyValue(f.key, c ?? "")} />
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
                            oninput={(e) => setPolicyValue(f.key, e.currentTarget.value)} />
                        </div>
                        {#if f.key === "update_not_before" && !fieldErr && !policyWarns[f.key] && !hasZoneSuffix(d.policyForm[f.key].value)}
                          {@const zoned = withZoneSuffix(d.policyForm[f.key].value, browserOffsetAt(d.policyForm[f.key].value))}
                          <p class="mt-1 flex flex-wrap items-center gap-2 text-2xs text-muted">
                            No zone: central reads this in ITS local time zone, not yours.
                            <Button size="sm" variant="ghost"
                              title="Append this browser's UTC offset on that date, so the hold ends at the moment you meant wherever central runs."
                              onclick={() => setPolicyValue(f.key, zoned)}>use {zoned.slice(d.policyForm[f.key].value.trim().length)} (this browser)</Button>
                          </p>
                        {/if}
                      {:else if f.kind === "presets"}
                        <!-- Toggle chips (aria-pressed): a bespoke segment-style
                             control, kept raw with token classes. -->
                        <div class="mt-1 flex flex-wrap gap-1">
                          {#each presetNames as p (p)}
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
                                setPolicyValue(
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
                          oninput={(e) => setPolicyValue(f.key, e.currentTarget.value)} />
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
                          oninput={(e) => setPolicyValue(f.key, e.currentTarget.value)} />
                      {/if}
                    {/if}
                  {/if}
                  {#if fieldErr}
                    <p id={errId} class="mt-1 text-2xs text-danger">{fieldErr}</p>
                  {:else if policyWarns[f.key]}
                    <p class="mt-1 text-2xs text-warn"
                      title="The stored value fails this console's check, but the server accepted it once, so saving other changes is not blocked. Edit it to clear the warning.">
                      Stored value: {policyWarns[f.key]}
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
      {#if openSections.advanced}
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

          {#if unknownKeys.length || unparsedKeys.length}
            <Alert tone="warn" live={false} class="mt-3 text-xs">
              {#if unknownKeys.length}
                <p>
                  <b>{unknownKeys.length} key(s) this console does not model</b>
                  are in this group and are preserved untouched on save (the
                  policy schema allows forward-compat keys so a newer agent can
                  read them): <code class="font-mono">{unknownKeys.join(", ")}</code>.
                </p>
              {/if}
              {#if unparsedKeys.length}
                <p class="mt-1">
                  <b>Unexpected value shape</b> for
                  <code class="font-mono">{unparsedKeys.join(", ")}</code> — the
                  fields above show these as “Inherit” but the stored value is
                  kept as-is. Fix them in the raw JSON below.
                </p>
              {/if}
            </Alert>
          {/if}

          <Button size="sm" class="mt-3" aria-expanded={rawOpen} onclick={openRaw}>{rawOpen ? "Hide" : "Show"} raw policy JSON{rawPending ? " (unapplied edits)" : ""}</Button>
          {#if rawOpen}
            <p class="mt-2 text-muted">
              {#if rawPending}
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
            <Field label="Raw policy JSON" error={rawError || undefined} class="mt-1">
              <Textarea
                size="sm"
                class="font-mono"
                rows={10}
                title="This group's whole policy section, including keys this console does not render (those round-trip untouched). Editing here is how you set a key the form has no field for."
                value={rawText}
                oninput={(e) => (rawEdit = e.currentTarget.value === rawLive ? null : e.currentTarget.value)} />
            </Field>
            <div class="mt-1 flex flex-wrap gap-2">
              <Button size="sm" disabled={!rawPending} onclick={applyRaw}>Apply JSON to the fields</Button>
              <Button size="sm" variant="ghost" disabled={rawEdit === null} onclick={discardRaw}>Discard raw edits</Button>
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
        {#if shadowedKeys.length}
          <!-- Layering preview, computed client-side because the draft is not
               saved yet. Amber rather than red: being overridden is a normal,
               intended state — it is only a surprise when nobody said so. -->
          <Alert tone="warn" live={false} class="mb-3 text-xs">
            <span title="These keys are set by a group with a HIGHER priority, which applies after this one. For any agent that is in both groups, that group's value wins. Agents in this group but not that one still get the value you set here.">
              <b>Overridden for agents that are also in a higher-priority group:</b>
              {#each shadowedKeys as s, i (s.key)}{i > 0 ? ", " : " "}<code class="font-mono">{s.key}</code> (by {s.by}){/each}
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

        {#if rolloutOpen}
          <div class="mt-3 rounded-control border border-border p-3">
            <div class="flex flex-wrap items-center gap-2">
              <span class="text-sm font-medium">Phased rollout</span>
              <span class="text-xs text-muted">
                up to {MAX_ROLLOUT_TIERS} tiers · percent of the fleet, and how long
                to wait after the previous tier
              </span>
              <div class="grow"></div>
              <Button size="sm" variant="ghost" onclick={() => (rolloutOpen = false)}>cancel rollout</Button>
            </div>
            <p class="mt-1 text-xs text-muted">
              Coverage is picked by a stable hash of each agent's id, so an agent
              never flaps in and out between polls. Members outside the active
              tier keep receiving version {d.currentVersion} until the last
              tier completes.
            </p>
            {#each tiers as t, i (i)}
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
                <Button size="sm" variant="ghost" aria-label="Remove tier {i + 1}" onclick={() => (tiers = tiers.filter((_, j) => j !== i))}>remove</Button>
                <!-- The running sum, because each row's number is a delay after
                     the PREVIOUS tier and operators reliably read it as "minutes
                     from the start". -->
                <span class="pb-1.5 text-2xs text-muted"
                  title="Cumulative wait from the rollout's start until this tier activates — the sum of every delay up to and including this row.">
                  ≈ {tierEtaMinutes(tiers, i)} min after start
                </span>
              </div>
            {/each}
            <div class="mt-2 flex flex-wrap items-end gap-3">
              <Button size="sm" disabled={tiers.length >= MAX_ROLLOUT_TIERS} onclick={addTier}>+ add tier</Button>
              <Field label="start at (optional)" class="w-56">
                <Input
                  type="datetime-local"
                  title="When the first tier activates. Blank starts at central's next minute tick. Interpreted in this browser's timezone and sent as UTC."
                  bind:value={rolloutStartsAt} />
              </Field>
            </div>
            {#if tierError}
              <!-- Live validation of the tier list; it clears as the tiers are fixed. -->
              <Alert tone="danger" class="mt-2">{tierError}</Alert>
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
    {policyKeyCount} policy key(s) will be written for this group.
  </span>
  <Button onclick={close}>Cancel</Button>
  {#if d.id !== null && !rolloutOpen}
    <Button
      title="Publish the new version behind a tiered schedule instead of delivering it to every member at once."
      onclick={openRollout}>Save &amp; phased rollout…</Button>
  {/if}
  {#if rolloutOpen}
    <Button variant="primary" disabled={dialogBusy || tierError !== null} onclick={() => saveGroup("rollout")}>
      {dialogBusy ? "Publishing…" : "Publish with rollout"}
    </Button>
  {:else}
    <Button
      variant="primary"
      disabled={dialogBusy}
      title="Publish a new version immediately — every member receives it on its next poll (~1 min). Asks first, naming how many agents that is. A name/description/priority-only edit publishes nothing."
      onclick={() => saveGroup("now")}>
      {dialogBusy ? "Saving…" : d.id === null ? "Create" : "Save & apply now"}
    </Button>
  {/if}
{/snippet}

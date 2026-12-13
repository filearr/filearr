// The Agents page's one state owner (P9 ruling 5). AgentsPage.svelte creates
// it once and provides it through context (`agentsContext`); the page — and,
// after the split, its section components — only render it and call its
// actions (read `c.x`, never destructure: the fields are reactive accessors).
//
// It owns every state cluster of the page: the fleet table (paging, summary,
// per-row action maps, membership drafts, the expanded row and its About
// panel), the effective-configuration cache and its epochs
// (`invalidateEffective` is the one way to drop it), the per-agent command
// history, enrollment tokens and the console installer, configuration groups
// and their dialog, and config-group and release rollouts. It also owns the
// one refresh gate (forced full vs poll parts, agentsFleet.ts), the 15 s
// poller and the 15 s clock: `show()` starts them when the page mounts and
// `destroy()` stops them. The poll loads only the parts the visible sub renders
// (`partsForSub`, P9 4b; the fleet summary is Fleet's); a sub switch loads the
// newly visible sub's parts at once, through the same gate.
//
// Single use: one instance per page mount. `destroy()` stops the timers but
// does not reset any state, and a destroyed controller is never shown again —
// a remounted page creates a new one.

import { getContext, setContext } from "svelte";
import type { AgentsSub } from "../routes";
import { pollResult, usePolling, type Poller } from "../polling";
import { refreshGate } from "../refreshGate";
import {
  COMMAND_HISTORY_LIMIT,
  actionErrorText,
  commandRow,
  createEpochs,
  createRefreshKinds,
  invalidated,
  partsForSub,
  lastPageStart,
  mergeCommandHead,
  pagedOffset,
  NO_PARTS,
  partFailed,
  partLoaded,
  partsDismissed,
  purgeCascadeOffer,
  runParts,
  sameIds,
  sectionStatus,
  toggledIds,
  type CommandRow,
  type PartState,
  type RefreshPart,
} from "../agentsFleet";
import { agentsSortArgs, reconcileFleetSort, sameSort, withAgentsSort } from "../agentsSort";
import type { SortState } from "../ui/sort";
import { COPY_FAILED, copyText } from "../clipboard";
import { confirm, toast } from "../ui";
import { intOrNull } from "../numInput";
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
} from "../configGroupPayload";
import { focusPanel, focusRowButton } from "../rowPanel";
import {
  buildPolicyDoc,
  formFromDoc,
  passthroughFromDoc,
  policyWarnings,
  unknownPolicyKeys,
  unparsedPolicyKeys,
  validatePolicyForm,
  type AgentPolicyDoc,
} from "../agentPolicyDoc";
import { MAX_ROLLOUT_TIERS, mergeDocuments, validateTiers, type ConfigLayer } from "../configGroups";
import { minimumsByName, type HostToolMinimum } from "../hostTools";
import { agentAboutMarkdown, type AgentAbout } from "../agentAbout";
import {
  MAX_COLLECTORS,
  addCollectorName,
  collectorEditorFromFetch,
  collectorsToSave,
  toggleCollector,
  type CollectorEditor,
} from "../inventoryCollectors";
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
} from "../api";

// Server-side pagination for the registered-agents table (see agentsTotal).
export const AGENTS_PAGE = 50;

/** One table for both kinds of live rollout: configuration rollouts first,
 *  then phased binary releases, each row tagged with its kind. */
export type RolloutRow =
  | { kind: "config"; key: string; r: RolloutOut }
  | { kind: "release"; key: string; r: ReleaseRolloutOut };

export type AgentsControllerInit = {
  /** `$props.id()` of the page: prefixes the ids it wires by hand. */
  uid: string;
  /** The sub the page currently shows (read when a refresh starts). */
  sub: () => AgentsSub | null;
};

export class AgentsController {
  readonly #uid: string;
  readonly #sub: () => AgentsSub | null;

  constructor(init: AgentsControllerInit) {
    this.#uid = init.uid;
    this.#sub = init.sub;
  }

  // Errors by origin. The page load, per part (P10 ruling 15): each part keeps
  // its own loaded flag and last error (`parts`, agentsFleet.ts). A section
  // shows an error block with Retry in its place while one of its parts has
  // never loaded and failed, and an Alert over the kept data when a part that
  // had loaded fails later (`section`). Every action error sits beside the
  // control that raised it, keyed by its row where the control is per-row,
  // until dismissed or retried.
  parts = $state<PartState>(NO_PARTS);
  /** `part` has landed at least once (its data is on screen). */
  partLoaded(part: RefreshPart): boolean {
    return this.parts.loaded.includes(part);
  }
  /** The visible section's state: ready once its parts have loaded, and its
   *  parts' errors (see `sectionStatus`). */
  section(sub: AgentsSub | null): { ready: boolean; error: string } {
    return sectionStatus(this.parts, sub);
  }
  /** Dismiss the Alert of `sub`: its loaded parts' errors are cleared. */
  dismissLoadError(sub: AgentsSub | null) {
    this.parts = partsDismissed(this.parts, sub);
  }
  /** The agents table's own page has landed (set as soon as it does, so the
   *  table is not held in its loading state while the summary and sweeps of
   *  the same run are still in flight). */
  get agentsLoaded(): boolean {
    return this.partLoaded("agents");
  }
  /** The last run had a part fail: the poller reads it to back off. */
  #runFailed = false;
  /** Fleet row actions (update … delete, and the re-hash band check), by agent id. */
  rowErr = $state<Record<string, string>>({});
  /** Saving an agent's configuration-group membership, by agent id. */
  memberErr = $state<Record<string, string>>({});
  /** Revoking / deleting an enrollment token, by token hash. */
  tokenErr = $state<Record<string, string>>({});
  /** Promote / cancel on a live rollout, by rollout id. */
  rolloutErr = $state<Record<string, string>>({});
  /** Deleting a configuration group, by group id. */
  groupErr = $state<Record<string, string>>({});
  /** The priority arrows of a configuration group, by group id. */
  reorderErr = $state<Record<string, string>>({});
  mintErr = $state("");
  installerErr = $state("");
  relErr = $state("");
  agents = $state<AgentOut[]>([]);
  tokens = $state<EnrollmentTokenOut[]>([]);
  groups = $state<ConfigGroupOut[]>([]);
  rollouts = $state<RolloutOut[]>([]);
  summary = $state<AgentFleetSummary | null>(null);

  // Server-side pagination for the registered-agents table: a large fleet can
  // reach hundreds/thousands of agents, so the console only ever loads one
  // window. The status header keeps its own one-query /agents/summary tallies.
  agentsTotal = $state(0);
  agentsOffset = $state(0);

  async agentsPage(delta: number) {
    this.agentsOffset = pagedOffset(this.agentsOffset, delta, this.agentsTotal, AGENTS_PAGE);
    await this.refresh();
  }

  // Server sort (P9 T5, ruling 7): the table is offset-paged, so it sorts on
  // the server, and the sort lives in the hash query
  // (`#/agents/fleet?sort=last_seen&order=desc`, agentsSort.ts). Null is the
  // server's default order, newest first.
  agentsSort = $state<SortState>(null);

  /** A header click (or the mobile sort row): replace — never push — the hash
   *  query, go back to the first page and reload through the gate, forced like
   *  a page turn. */
  async setAgentsSort(sort: SortState) {
    if (sameSort(sort, this.agentsSort)) return;
    this.agentsSort = sort;
    this.agentsOffset = 0;
    history.replaceState(null, "", location.pathname + location.search + withAgentsSort(location.hash, sort));
    await this.refresh();
  }

  /** Adopt the sort the hash asks for when Fleet is shown (first page on a
   *  change). The load that showing Fleet starts uses it. A hash with no sort
   *  (a SubNav round trip) keeps the held sort and gets it written back —
   *  replaced, never pushed (reconcileFleetSort). */
  #sortFromHash() {
    const { sort, writeHash } = reconcileFleetSort(location.hash, this.agentsSort);
    if (writeHash !== null) history.replaceState(null, "", location.pathname + location.search + writeHash);
    if (sameSort(sort, this.agentsSort)) return;
    this.agentsSort = sort;
    this.agentsOffset = 0;
  }

  #listAgents() {
    const { sort, order } = agentsSortArgs(this.agentsSort);
    return listAgents(AGENTS_PAGE, this.agentsOffset, sort, order);
  }

  // The row's online dot is the server's `online` flag (same threshold as the
  // fleet tiles); relative times are rendered against this ticking clock so
  // "2 min ago" keeps moving between polls.
  now = $state(Date.now());

  async #refreshSummary() {
    try {
      this.summary = await getAgentSummary();
    } catch {
      /* transient — keep last-known tallies */
    }
  }

  // One refresh at a time (refreshGate.ts, P7). The 15 s poll makes a plain
  // call, which joins a run already in flight. Every mutation reloads through
  // `refresh()` — never a direct reload of one list — which requests a FULL
  // run and forces the gate: one trailing run after the current one, so what
  // it shows was fetched after the action and an older poll can never land
  // over it. A full run loads every part; the poll and a sub switch load only
  // the parts the visible sub renders (`refreshParts` / `partsForSub`,
  // Node-tested), plus any part that has not loaded yet or whose last load
  // failed (`runParts`, P10 ruling 15): a failing part is retried alone, and
  // never holds the parts that did load.
  #refreshKinds = createRefreshKinds();
  #gatedRefresh = refreshGate(() => this.#loadAll());
  refresh = () => {
    this.#refreshKinds.request();
    return this.#gatedRefresh({ force: true });
  };

  async #loadAll() {
    const parts = runParts(this.#refreshKinds.take(), this.#sub(), this.parts);
    let failed = false;
    // Each part lands (or fails) on its own: one failing read never blanks
    // what the others fetched.
    const load = async (part: RefreshPart, fn: () => Promise<unknown>) => {
      if (!parts.has(part)) return;
      try {
        await fn();
        this.parts = partLoaded(this.parts, part);
      } catch (e) {
        failed = true;
        this.parts = partFailed(this.parts, part, errorMessage(e));
      }
    };
    await Promise.all([
      load("agents", () => this.#loadAgentsPage()),
      load("tokens", async () => {
        this.tokens = await listEnrollmentTokens();
      }),
      load("groups", async () => {
        this.groups = await listConfigGroups();
      }),
      // Live rollouts feed the rollouts card and the per-group status chip.
      // Swallowed on failure (keeps last-known): an advisory read.
      load("rollouts", () => this.#reloadRollouts()),
    ]);
    const open = this.expanded && this.agents.some((a) => a.id === this.expanded) ? this.expanded : null;
    await Promise.all([
      load("summary", () => this.#refreshSummary()),
      load("sweeps", () => this.#refreshSweeps()),
      // Own error slots: a failed detail read must not blank the table.
      load("expanded", async () => {
        if (open) await Promise.all([this.loadEffective(open, true), this.refreshCommands(open)]);
      }),
    ]);
    this.#runFailed = failed;
  }

  async #loadAgentsPage() {
    const page = await this.#listAgents();
    this.agents = page.items;
    this.agentsTotal = page.total;
    // A shrink (revoke-purge on the last page) can strand the offset past the
    // end — snap back and refetch the final page (inside the gate, so no other
    // refresh interleaves with it).
    if (this.agentsOffset > 0 && this.agentsOffset >= page.total) {
      this.agentsOffset = lastPageStart(page.total, AGENTS_PAGE);
      const last = await this.#listAgents();
      this.agents = last.items;
      this.agentsTotal = last.total;
    }
  }

  #poller: Poller | undefined;
  #clock: ReturnType<typeof setInterval> | undefined;
  #shownSub: AgentsSub | null | undefined = undefined;
  #destroyed = false;

  /** The shell calls this with every `sub` it renders. The first call does the
   *  first (full) load, the static lookups, and starts the poller and the
   *  clock; a later switch loads the newly visible sub's parts at once. */
  show(sub: AgentsSub | null) {
    if (this.#destroyed) return;
    if (sub === "fleet" && sub !== this.#shownSub) this.#sortFromHash();
    if (this.#shownSub !== undefined) {
      if (sub === this.#shownSub) return;
      this.#shownSub = sub;
      // Through the gate (forced, so it runs even when a poll is in flight —
      // that one started for the previous sub): never beside a mutation's
      // reload. Nothing to load for a sub without parts.
      if (!partsForSub(sub).length) return;
      this.#refreshKinds.requestSwitch();
      void this.#gatedRefresh({ force: true });
      return;
    }
    this.#shownSub = sub;
    void this.refresh();
    this.#loadToolMinimums();
    this.#loadPresets();
    // The page rides one 15 s tick through the gate, loading whatever the
    // visible sub renders — on Fleet the tiles' summary, the agents table
    // (status, last seen, online, update/suspend badges), the sweep badges and
    // the expanded row; rollouts (the engine promotes on central's own minute
    // tick) on Groups and Rollouts. A tick that lands mid-refresh joins it.
    // A tick whose run had any requested part fail rejects to the poller so
    // it backs off; the gate, its forced-full/poll kinds and the UI are
    // unchanged.
    this.#poller = usePolling(() => pollResult(this.#gatedRefresh(), () => this.#runFailed), 15000);
    this.#clock = setInterval(() => (this.now = Date.now()), 15000);
  }

  destroy() {
    this.#destroyed = true;
    this.#poller?.stop();
    if (this.#clock) clearInterval(this.#clock);
  }


  // --- configuration groups: the ONE grouping --------------------------------
  // `groups` arrives in MERGE order (the server sorts by priority then name), so
  // the table and every checkbox list below can render it as-is: top to bottom
  // reads as "what overrides what". Global is always first.
  groupsById = $derived(new Map(this.groups.map((g) => [g.id, g])));

  /** The EXPLICIT groups an agent is in, in merge order. Global is implicit and
   *  deliberately not listed here — it is on every row, so printing it on every
   *  row would be noise; the effective-config viewer names it where it matters. */
  groupsOf(a: AgentOut): ConfigGroupOut[] {
    return this.groups.filter((g) => !g.is_system && a.config_group_ids.includes(g.id));
  }

  async #reloadRollouts() {
    try {
      // No status filter = live only (scheduled + running), which is exactly
      // what the card renders. Finished rollouts are history, not status.
      this.rollouts = await listConfigRollouts();
    } catch {
      /* keep last-known — an advisory card must not fail the page */
    }
    try {
      this.relRollouts = await listReleaseRollouts();
    } catch {
      /* same */
    }
  }

  // --- phased BINARY release rollouts (roadmap §23) --------------------------
  // Same tier engine as the config rollouts; the target is a version string
  // central can offer (its baked agent version, or an uploaded signed release).
  relRollouts = $state<ReleaseRolloutOut[]>([]);
  relFormOpen = $state(false);
  relVersion = $state("");
  relTiers = $state<RolloutTier[]>([]);
  relStartsAt = $state("");
  relBusy = $state(false);
  relTierError = $derived(this.relFormOpen ? validateTiers(this.relTiers) : null);
  /** Versions central is currently offering to at least one agent — the
   *  natural targets for a phased rollout (usually exactly one: the baked
   *  central version every stale agent would take). */
  offerableVersions = $derived(
    Array.from(new Set(this.agents.map((a) => a.update_target).filter((v): v is string => !!v))),
  );
  openRelForm = () => {
    this.relFormOpen = true;
    if (!this.relVersion) this.relVersion = this.offerableVersions[0] ?? "";
    if (!this.relTiers.length)
      this.relTiers = [
        { percent: 10, delay_minutes: 0 },
        { percent: 50, delay_minutes: 60 },
        { percent: 100, delay_minutes: 60 },
      ];
  }
  submitRelRollout = async () => {
    if (this.relTierError || !this.relVersion.trim()) return;
    this.relBusy = true;
    this.relErr = "";
    try {
      await createReleaseRollout(this.relVersion.trim(), {
        tiers: this.relTiers,
        starts_at: this.relStartsAt ? new Date(this.relStartsAt).toISOString() : null,
      });
      this.relFormOpen = false;
      this.relStartsAt = "";
      this.invalidateEffective();
      await this.refresh();
    } catch (e) {
      this.relErr = `release rollout: ${errorMessage(e)}`;
    } finally {
      this.relBusy = false;
    }
  }
  async promoteRelRollout(r: ReleaseRolloutOut) {
    const ok = await confirm({
      title: `Promote the ${r.release_version} rollout?`,
      message: `Promote the ${r.release_version} rollout to its next tier now? A tier only ever widens.`,
      confirmLabel: "Promote now",
    });
    if (!ok) return;
    this.rolloutBusy[r.id] = true;
    this.rolloutErr[r.id] = "";
    try {
      await promoteReleaseRollout(r.id);
      this.invalidateEffective();
      await this.refresh();
    } catch (e) {
      this.rolloutErr[r.id] = `promote: ${errorMessage(e)}`;
    } finally {
      this.rolloutBusy[r.id] = false;
    }
  }
  async cancelRelRollout(r: ReleaseRolloutOut) {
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
    this.rolloutBusy[r.id] = true;
    this.rolloutErr[r.id] = "";
    try {
      await cancelReleaseRollout(r.id);
      this.invalidateEffective();
      await this.refresh();
    } catch (e) {
      this.rolloutErr[r.id] = `cancel: ${errorMessage(e)}`;
    } finally {
      this.rolloutBusy[r.id] = false;
    }
  }

  // --- per-agent membership editing (agent detail row) -----------------------
  // A full REPLACE endpoint, so the editor holds a draft set and PUTs the whole
  // thing. Editing in place against `a.config_group_ids` would make each
  // checkbox its own round trip and let a slow response undo a later tick.
  memberDraft = $state<Record<string, string[]>>({});
  savingMembers = $state<Record<string, boolean>>({});

  memberIds = (a: AgentOut): string[] => this.memberDraft[a.id] ?? a.config_group_ids;

  toggleMembership(a: AgentOut, groupId: string, on: boolean) {
    this.memberDraft[a.id] = toggledIds(this.memberIds(a), groupId, on);
  }

  membersDirty = (a: AgentOut): boolean => {
    const draft = this.memberDraft[a.id];
    if (!draft) return false;
    return !sameIds(draft, a.config_group_ids);
  };

  async saveMembership(a: AgentOut) {
    const ids = this.memberIds(a);
    // Consequential and fleet-visible (it changes the document the machine
    // receives), so it confirms like the other agent-scoped actions.
    const names = ids.map((id) => this.groupsById.get(id)?.name ?? id);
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
    this.savingMembers[a.id] = true;
    this.memberErr[a.id] = "";
    try {
      const res = await setAgentConfigGroups(a.id, ids);
      a.config_group_ids = res.group_ids;
      this.agents = this.agents; // trigger reactivity
      delete this.memberDraft[a.id];
      // The membership change rewrites the effective document, so the cached
      // viewer payload is stale the instant this returns.
      this.invalidateEffective(a.id);
      toast(`Saved the configuration groups of "${a.name}". It picks them up at its next poll.`, { tone: "ok" });
      await this.refresh();
    } catch (e) {
      this.memberErr[a.id] = `configuration groups for ${a.name}: ${errorMessage(e)}`;
      delete this.memberDraft[a.id];
      await this.refresh(); // resync the checkboxes to server truth
    } finally {
      this.savingMembers[a.id] = false;
    }
  }

  // Per-agent "update at next check-in": queue a self_update command. The
  // button only renders when the list said update_available && !update_pending,
  // but a 409 can still race (someone else clicked / agent just updated) — the
  // refresh resyncs either way.
  updating: Record<string, boolean> = $state({});
  async updateAgentNow(id: string, name: string) {
    this.updating[id] = true;
    this.rowErr[id] = "";
    try {
      await triggerAgentUpdate(id);
      toast(`Update queued for "${name}". It applies at the agent's next check-in.`, { tone: "ok" });
      await this.refresh();
    } catch (e) {
      this.rowErr[id] = `update ${name}: ${errorMessage(e)}`;
      await this.refresh();
    } finally {
      this.updating[id] = false;
    }
  }

  // Suspend/resume + local maintenance (2026-08-09): queue agent-scoped
  // commands, applied at the next check-in; `health.suspended` is the applied
  // truth the badge renders (so a just-clicked suspend shows after ~1 min).
  suspending: Record<string, boolean> = $state({});
  async toggleSuspend(a: AgentOut) {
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
    this.suspending[a.id] = true;
    this.rowErr[a.id] = "";
    try {
      await suspendAgent(a.id, want);
      toast(
        `${want ? "Suspend" : "Resume"} queued for "${a.name}". It applies at the agent's next check-in; the badge follows its next health report.`,
        { tone: "ok" },
      );
      await this.refresh();
    } catch (e) {
      this.rowErr[a.id] = `suspend ${a.name}: ${errorMessage(e)}`;
    } finally {
      this.suspending[a.id] = false;
    }
  }

  maintaining: Record<string, boolean> = $state({});
  async maintainAgent(a: AgentOut) {
    this.maintaining[a.id] = true;
    this.rowErr[a.id] = "";
    try {
      await runAgentMaintenance(a.id);
      toast(`Maintenance queued for "${a.name}". Follow it in the row's command history.`, { tone: "ok" });
      await this.refresh();
    } catch (e) {
      this.rowErr[a.id] = `maintenance ${a.name}: ${errorMessage(e)}`;
    } finally {
      this.maintaining[a.id] = false;
    }
  }

  // Re-extract (extraction parity phase 3, 2026-08-10): the agent sweeps its
  // EXISTING local index and re-runs extraction over items a scan will never
  // touch again — everything catalogued before `extract_enabled` was on, or
  // before that host gained ffprobe/exiftool/poppler/tesseract. Central holds
  // no cursor: it enqueues the command and the agent resumes its own sweep.
  reextracting: Record<string, boolean> = $state({});
  // Agent ids with a queued/in-flight `reextract`. The equivalent flag for
  // self_update (`update_pending`) is computed on the agents list; there is no
  // per-kind flag for this one, so the page asks the command endpoint directly —
  // TWO requests for the whole table (pending + picked_up), not one per row.
  sweeping = $state<Set<string>>(new Set());
  // Agent ids with a queued/in-flight `rehash_sweep` (QH-T6). A SEPARATE set
  // from `sweeping`, not a merged one: the two sweeps have independent cursors
  // and independent 409 guards, so an agent can legitimately be running both,
  // and each button must disable only on its own kind.
  rehashing = $state<Set<string>>(new Set());
  async #refreshSweeps() {
    try {
      const [queued, running, rhQueued, rhRunning] = await Promise.all([
        listAgentCommands(undefined, 200, { kind: "reextract", state: "pending" }),
        listAgentCommands(undefined, 200, { kind: "reextract", state: "picked_up" }),
        listAgentCommands(undefined, 200, { kind: "rehash_sweep", state: "pending" }),
        listAgentCommands(undefined, 200, { kind: "rehash_sweep", state: "picked_up" }),
      ]);
      this.sweeping = new Set([...queued, ...running].map((c) => c.agent_id));
      this.rehashing = new Set([...rhQueued, ...rhRunning].map((c) => c.agent_id));
    } catch {
      /* transient — keep the last-known sweep sets (the badges are advisory) */
    }
  }

  reconciling: Record<string, boolean> = $state({});

  async reconcileNow(a: AgentOut) {
    this.reconciling[a.id] = true;
    this.rowErr[a.id] = "";
    try {
      await reconcileAgent(a.id);
      toast(`Reconcile queued for "${a.name}". Follow it in the row's command history.`, { tone: "ok" });
      await this.refresh();
    } catch (e) {
      this.rowErr[a.id] = actionErrorText(e, `A reconcile is already queued or running on "${a.name}".`);
    } finally {
      this.reconciling[a.id] = false;
    }
  }

  // 2026-08-23: the run-it-now handle for host inventory (permission snapshots
  // included). Uses the agent's effective group inventory settings, so the
  // group dialog remains the one place the collectors/paths are authored.
  inventorying: Record<string, boolean> = $state({});

  async inventoryNow(a: AgentOut) {
    this.inventorying[a.id] = true;
    this.rowErr[a.id] = "";
    try {
      await inventoryAgent(a.id);
      toast(`Inventory queued for "${a.name}". Follow it in the row's command history.`, { tone: "ok" });
      await this.refresh();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        this.rowErr[a.id] = actionErrorText(e, `An inventory run is already queued or running on "${a.name}".`);
      } else if (e instanceof ApiError && e.status === 422) {
        this.rowErr[a.id] = `"${a.name}": ${errorMessage(e)} — see the agent's group settings, Inventory section.`;
      } else {
        this.rowErr[a.id] = errorMessage(e);
      }
    } finally {
      this.inventorying[a.id] = false;
    }
  }

  async reextract(a: AgentOut) {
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
    this.reextracting[a.id] = true;
    this.rowErr[a.id] = "";
    try {
      await reextractAgent(a.id);
      toast(`Re-extract queued for "${a.name}". Follow it in the row's command history.`, { tone: "ok" });
      await this.refresh();
    } catch (e) {
      // A plain 409 = the single-sweep guard (two sweeps would fight over one
      // cursor). A structured 409 (agent_pending) speaks for itself.
      this.rowErr[a.id] = `re-extract ${a.name}: ${actionErrorText(e, "a sweep is already running on this agent")}`;
      await this.refresh(); // resync the badge — a 409 means one IS in flight
    } finally {
      this.reextracting[a.id] = false;
    }
  }

  // Re-hash (quick_hash migration, QH-T6, 2026-08-12): the agent re-reads every
  // file in its index between 64 KiB and 128 KiB and corrects the hashes the
  // pre-2026-07-18 hasher got wrong (it read a fixed 64 KiB head and skipped the
  // rest of the band, producing false duplicates). Nothing else can fix those
  // rows: the agent's scan only re-hashes files whose size or mtime moved, and
  // central neither holds the files nor any hash provenance for agent rows.
  rehashingNow: Record<string, boolean> = $state({});
  // Advanced knobs, per agent so two open rows cannot clobber each other's
  // draft. Empty string = "use the default", which is the case that must stay
  // one click away — the defect band is the right answer for ~every operator.
  rehashBand: Record<string, { min: string; max: string; items: string }> = $state({});
  bandOf = (id: string) => this.rehashBand[id] ?? { min: "", max: "", items: "" };

  async rehashSweep(a: AgentOut) {
    const b = this.bandOf(a.id);
    const min = b.min.trim() === "" ? 65537 : Number(b.min);
    const max = b.max.trim() === "" ? 131072 : Number(b.max);
    const items = b.items.trim() === "" ? undefined : Number(b.items);
    this.rowErr[a.id] = "";
    if (!Number.isFinite(min) || !Number.isFinite(max) || min < 1 || min > max) {
      this.rowErr[a.id] = `re-hash ${a.name}: the size band must satisfy 0 < min ≤ max`;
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
    this.rehashingNow[a.id] = true;
    try {
      await rehashSweepAgent(a.id, {
        min_size: min,
        max_size: max,
        ...(items !== undefined ? { max_items: items } : {}),
      });
      toast(`Re-hash queued for "${a.name}". Follow it in the row's command history.`, { tone: "ok" });
      await this.refresh();
    } catch (e) {
      // A plain 409 = the single-sweep guard (two sweeps would fight over one cursor).
      this.rowErr[a.id] = `re-hash ${a.name}: ${actionErrorText(e, "a hash migration is already running on this agent")}`;
      await this.refresh(); // resync the badge — a 409 means one IS in flight
    } finally {
      this.rehashingNow[a.id] = false;
    }
  }

  // --- per-agent detail: capabilities vs. effective policy -------------------
  // "Which of my settings does THIS agent actually honour?" Extraction capability
  // is a property of the agent HOST (ffprobe/tesseract/exiftool on PATH), not of
  // the build, so a fleet-wide `extract_ocr: true` can be silently dead on some
  // machines. The effective document is fetched LAZILY on expand — one request per
  // agent an operator actually opens, never one per table row.

  expanded = $state<string | null>(null);
  effective = $state<Record<string, EffectiveConfigOut>>({});
  effLoading = $state<Record<string, boolean>>({});
  effError = $state<Record<string, string>>({});
  /** The FULL effective-configuration report is a second, opt-in disclosure
   *  inside the already-expanded detail row: ~30 keys with source badges is a
   *  wall, and the common question ("what will this agent ignore") is answered
   *  by the extraction summary above it. */
  effFull = $state<Record<string, boolean>>({});

  toggleEffFull(id: string) {
    this.effFull[id] = !this.effFull[id];
  }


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
  toolMinimums = $state<Record<string, HostToolMinimum>>({});
  async #loadToolMinimums() {
    try {
      this.toolMinimums = minimumsByName(await listHostToolMinimums());
    } catch {
      /* see above — the verdict still colours the chip */
    }
  }


  // The effective document changes whenever a group is saved, restored,
  // deleted or reordered, a membership changes, a rollout moves, or the agent
  // confirms a generation, so the cache is invalidated by every one of those
  // actions and the expanded row re-reads it on each poll. A load that started
  // before an invalidation is dropped when it lands (epochs).
  #effEpochs = createEpochs();

  /** `force` re-reads even when cached; with a cached value it revalidates
   *  quietly (no loading block, and a failed re-read keeps what is shown). */
  async loadEffective(id: string, force = false) {
    if (!force && (this.effective[id] || this.effLoading[id])) return;
    const t = this.#effEpochs.token(id);
    const quiet = force && !!this.effective[id];
    if (!quiet) {
      this.effLoading[id] = true;
      this.effError[id] = "";
    }
    try {
      const r = await getEffectiveConfig(id);
      if (this.#effEpochs.current(id, t)) {
        this.effective[id] = r;
        this.effError[id] = "";
      }
    } catch (e) {
      if (!quiet && this.#effEpochs.current(id, t)) this.effError[id] = errorMessage(e);
    } finally {
      if (!quiet && this.#effEpochs.current(id, t)) this.effLoading[id] = false;
    }
  }

  /** Drop one agent's cached effective configuration, or every agent's when
   *  no id is given; the expanded row re-reads at once. */
  invalidateEffective(agentId?: string) {
    this.#effEpochs.invalidate(agentId);
    this.effective = invalidated(this.effective, agentId);
    if (agentId === undefined) this.effLoading = {};
    else delete this.effLoading[agentId];
    if (this.expanded && (agentId === undefined || agentId === this.expanded)) void this.loadEffective(this.expanded);
  }

  // --- per-agent command history (I21, ruling 8) ---------------------------------
  // The expanded row lists the agent's newest commands (state, times, failure
  // reason) with Cancel on queued ones. Newest-first with a keyset cursor
  // (`before` = the oldest id shown); the poll re-reads the head and keeps any
  // older pages already loaded.
  cmdHistory = $state<Record<string, AgentCommandOut[]>>({});
  cmdMore = $state<Record<string, boolean>>({});
  cmdLoading = $state<Record<string, boolean>>({});
  cmdOlderBusy = $state<Record<string, boolean>>({});
  cmdError = $state<Record<string, string>>({});
  /** Cancel errors, by command id, shown beside the row. */
  cmdCancelErr = $state<Record<string, string>>({});
  cmdCancelling = $state<Record<string, boolean>>({});

  async refreshCommands(agentId: string) {
    if (!this.cmdHistory[agentId]) this.cmdLoading[agentId] = true;
    try {
      const head = await listAgentCommands(agentId, COMMAND_HISTORY_LIMIT);
      const merged = mergeCommandHead(this.cmdHistory[agentId] ?? [], head);
      // Older pages kept: their "more" flag still stands. Otherwise the head
      // is the whole list and a full head means there may be older ones.
      if (merged.length === head.length) this.cmdMore[agentId] = head.length === COMMAND_HISTORY_LIMIT;
      this.cmdHistory[agentId] = merged;
      this.cmdError[agentId] = "";
    } catch (e) {
      this.cmdError[agentId] = errorMessage(e);
    } finally {
      this.cmdLoading[agentId] = false;
    }
  }

  async olderCommands(agentId: string) {
    const list = this.cmdHistory[agentId] ?? [];
    const before = list[list.length - 1]?.id;
    if (!before) return;
    this.cmdOlderBusy[agentId] = true;
    try {
      const page = await listAgentCommands(agentId, COMMAND_HISTORY_LIMIT, { before });
      const cur = this.cmdHistory[agentId] ?? [];
      // A poll may have replaced the list meanwhile; append only where it
      // still ends at the cursor this page continues from.
      if (cur[cur.length - 1]?.id === before) {
        this.cmdHistory[agentId] = [...cur, ...page];
        this.cmdMore[agentId] = page.length === COMMAND_HISTORY_LIMIT;
      }
      this.cmdError[agentId] = "";
    } catch (e) {
      this.cmdError[agentId] = errorMessage(e);
    } finally {
      this.cmdOlderBusy[agentId] = false;
    }
  }

  async cancelCommand(a: AgentOut, row: CommandRow) {
    const ok = await confirm({
      title: `Cancel the ${row.kind} command on "${a.name}"?`,
      message:
        "If the agent has not picked it up yet it never runs. If it already has, central marks it cancelled and ignores its result.",
      confirmLabel: "Cancel command",
      cancelLabel: "Keep it",
    });
    if (!ok) return;
    this.cmdCancelling[row.id] = true;
    this.cmdCancelErr[row.id] = "";
    try {
      const res = await cancelAgentCommand(row.id);
      toast(`The ${row.kind} command on "${a.name}" is now ${commandRow(res).state}.`, { tone: "ok" });
    } catch (e) {
      this.cmdCancelErr[row.id] = errorMessage(e);
    } finally {
      this.cmdCancelling[row.id] = false;
    }
    // Either way the row's state moved (or was already terminal): the forced
    // refresh re-reads the open row's history and the sweep badges.
    await this.refresh();
  }

  // Below-table panels (agent details, a history version's JSON) open from a
  // row button but render after the whole table, so opening one moves focus
  // to its heading and closing it from the panel returns focus to the row's
  // button. DataTable renders each cell twice (one copy hidden by CSS), so the
  // button is found by a data attribute and the visible copy is picked.
  detailsId = (agentId: string) => `${this.#uid}-details-${agentId}`;
  historyJsonId = (seq: number) => `${this.#uid}-history-json-${seq}`;

  async toggleDetail(a: AgentOut) {
    if (this.expanded === a.id) {
      this.expanded = null;
      return;
    }
    this.expanded = a.id;
    void focusPanel(`${this.detailsId(a.id)}-heading`);
    // Forced: a cached document may be from before a change made while the
    // row was closed (only the open row is re-read by the poll).
    await Promise.all([this.loadEffective(a.id, true), this.refreshCommands(a.id)]);
  }

  hideDetail(a: AgentOut) {
    this.expanded = null;
    void focusRowButton("data-details-for", a.id);
  }

  toggleHistoryJson(h: ConfigVersionOut) {
    if (this.historyOpenSeq === h.seq) {
      this.historyOpenSeq = null;
      return;
    }
    this.historyOpenSeq = h.seq;
    void focusPanel(`${this.historyJsonId(h.seq)}-heading`);
  }

  hideHistoryJson(h: ConfigVersionOut) {
    this.historyOpenSeq = null;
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
  aboutOpen = $state<Record<string, boolean>>({});
  about = $state<Record<string, AgentAbout>>({});
  aboutLoading = $state<Record<string, boolean>>({});
  aboutError = $state<Record<string, string>>({});
  /** The module table is collapsed inside the panel that is itself collapsed:
   *  ~120 rows of Go modules is the longest thing on this page by far, and it
   *  is read once a year when a CVE lands in a transitive dependency. */
  modulesOpen = $state<Record<string, boolean>>({});
  aboutCopied = $state<string | null>(null);

  async toggleAbout(a: AgentOut) {
    this.aboutOpen[a.id] = !this.aboutOpen[a.id];
    if (this.aboutOpen[a.id]) await this.loadAbout(a);
  }

  async loadAbout(a: AgentOut) {
    if (this.about[a.id] || this.aboutLoading[a.id]) return;
    this.aboutLoading[a.id] = true;
    this.aboutError[a.id] = "";
    try {
      this.about[a.id] = await agentAbout(a.id);
    } catch (e) {
      this.aboutError[a.id] = errorMessage(e);
    } finally {
      this.aboutLoading[a.id] = false;
    }
  }

  async copyAbout(a: AgentOut) {
    const report = this.about[a.id];
    if (!report) return;
    if (!(await copyText(agentAboutMarkdown(report)))) return toast(COPY_FAILED, { tone: "warn" });
    this.aboutCopied = a.id;
    setTimeout(() => (this.aboutCopied = null), 2000);
  }


  async dropAgent(id: string, name: string) {
    const ok = await confirm({
      title: `Revoke agent "${name}"?`,
      message: "It will be denied all replication/config access.",
      confirmLabel: "Revoke",
      tone: "danger",
    });
    if (!ok) return;
    this.rowErr[id] = "";
    try {
      await revokeAgent(id);
      toast(`Revoked "${name}".`, { tone: "ok" });
      await this.refresh();
    } catch (e) {
      this.rowErr[id] = errorMessage(e);
    }
  }
  // Hard delete: 409 while the agent still owns libraries/items — that message
  // surfaces verbatim (preserve the 409-owns-data messaging).
  async purgeAgent(id: string, name: string) {
    const ok = await confirm({
      title: `DELETE agent "${name}" permanently?`,
      message: "This is a hard delete and cannot be undone. It only succeeds while the agent owns no libraries or items.",
      confirmLabel: "Delete agent",
      tone: "danger",
      typedName: name,
    });
    if (!ok) return;
    this.rowErr[id] = "";
    try {
      await deleteAgent(id);
      toast(`Deleted agent "${name}".`, { tone: "ok" });
      await this.refresh();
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
            await this.refresh();
            return;
          } catch (e2) {
            this.rowErr[id] = errorMessage(e2);
            return;
          }
        }
        return;
      }
      this.rowErr[id] = errorMessage(e);
    }
  }

  // --- enrollment tokens -----------------------------------------------------
  // The token carries group NAMES, not ids: it is minted before the agent
  // exists and is frequently pasted into an installer by hand. Every enrolling
  // agent joins Global regardless, so an empty selection is a valid, complete
  // answer rather than "no configuration".
  newGroupNames = $state<string[]>([]);
  newTtl = $state<number | undefined>(undefined);
  minting = $state(false);
  minted = $state<{ token: string; expires_at: string } | null>(null);
  mintedCopied = $state(false);

  toggleMintGroup(name: string, on: boolean) {
    this.newGroupNames = toggledIds(this.newGroupNames, name, on);
  }

  mint = async () => {
    this.minting = true;
    this.mintedCopied = false;
    this.mintErr = "";
    try {
      const r = await mintEnrollmentToken(this.newGroupNames, this.newTtl || undefined);
      this.minted = { token: r.token, expires_at: r.expires_at };
      await this.refresh();
    } catch (e) {
      this.mintErr = errorMessage(e);
    } finally {
      this.minting = false;
    }
  }
  copyMinted = async () => {
    if (this.minted) this.mintedCopied = await copyText(this.minted.token);
  }
  async dropToken(hash: string, force = false) {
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
    this.tokenErr[hash] = "";
    try {
      await revokeEnrollmentToken(hash, force);
      await this.refresh();
    } catch (e) {
      this.tokenErr[hash] = errorMessage(e);
    }
  }

  // --- console installer -----------------------------------------------------
  insName = $state("");
  // Ids here (unlike the token mint): the installer request resolves them
  // server-side and writes the resulting NAMES into the sidecar.
  insGroupIds = $state<string[]>([]);
  insLogLevel = $state("");

  toggleInsGroup(id: string, on: boolean) {
    this.insGroupIds = toggledIds(this.insGroupIds, id, on);
  }
  issuing = $state(false);
  installer = $state<InstallerConfigOut | null>(null);
  sidecarCopied = $state(false);
  hintCopied = $state<string | null>(null);

  sidecarJson = $derived(this.installer ? JSON.stringify(this.installer.sidecar, null, 2) : "");

  issueInstaller = async () => {
    this.issuing = true;
    this.sidecarCopied = false;
    this.hintCopied = null;
    this.installerErr = "";
    try {
      this.installer = await issueInstallerConfig({
        agent_name: this.insName.trim() || null,
        config_group_ids: this.insGroupIds,
        log_level: this.insLogLevel || null,
      });
      await this.refresh(); // the mint created a new token row
    } catch (e) {
      this.installerErr = errorMessage(e);
    } finally {
      this.issuing = false;
    }
  }
  copySidecar = async () => {
    if (this.sidecarJson) this.sidecarCopied = await copyText(this.sidecarJson);
  }
  downloadSidecar = () => {
    if (!this.sidecarJson) return;
    const blob = new Blob([this.sidecarJson], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "filearr-agent.json";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }
  async copyHint(os: "windows" | "linux" | "macos") {
    if (!this.installer) return;
    if (await copyText(this.installer.install_hint[os])) this.hintCopied = os;
  }

  // --- config-group CRUD dialog ---------------------------------------------
  /** Advanced blocks stay collapsed until asked for. */
  advancedOpen = $state(false);
  dialog = $state<GroupForm | null>(null);
  dialogError = $state("");
  /** A 409 the footer offers a way out of (reload / cancel rollout and publish). */
  dialogConflict = $state<GroupConflict | null>(null);
  /** The publish mode of the attempt that hit `rollout_active`, for the retry. */
  conflictMode = $state<"now" | "rollout">("now");
  dialogBusy = $state(false);

  // Discard check for the dialog (Modal `dirty`): the form as it was opened,
  // and the inventory collectors it was opened with (the collector editor
  // lives outside the form and loads after it opens).
  #dialogBaseline = "";
  #collectorBaseline = "";
  // The phased-rollout draft (tiers + start time) lives in the footer, outside
  // the form, so it has its own baseline.
  #rolloutBaseline = "";
  #collectorKey = (names: string[]): string => [...names].sort().join("\n");
  #rolloutKey = (): string => JSON.stringify([this.tiers, this.rolloutStartsAt]);
  markDialogClean(storedCollectors: string[]) {
    this.#dialogBaseline = JSON.stringify(this.dialog);
    this.#collectorBaseline = this.#collectorKey(storedCollectors);
    this.#rolloutBaseline = this.#rolloutKey();
  }
  dialogDirty = (): boolean => {
    if (!this.dialog) return false;
    if (this.rawPending) return true;
    if (JSON.stringify(this.dialog) !== this.#dialogBaseline) return true;
    if (this.#rolloutKey() !== this.#rolloutBaseline) return true;
    return this.#collectorKey(collectorsToSave(this.collectorEditor, this.dialog.collectorsText)) !== this.#collectorBaseline;
  }
  /** The live rollout of the group being edited: from the polled rollouts list
   *  (so it follows the tiers and disappears when done), else the group row's. */
  dialogRollout = $derived.by(() => {
    const id = this.dialog?.id;
    if (!id) return null;
    const live = this.rollouts.find((r) => r.group_id === id && (r.status === "scheduled" || r.status === "running"));
    if (live) return live;
    return this.groups.find((g) => g.id === id)?.active_rollout ?? null;
  });
  dialogTitle = $derived(
    !this.dialog
      ? ""
      : this.dialog.id === null
        ? "New configuration group"
        : this.dialog.isSystem
          ? "Edit the Global group"
          : `Edit “${this.dialog.name}”`,
  );

  // --- dialog section accordion ----------------------------------------------
  // The dialog now holds ~40 fields (settings + every policy key), so everything
  // except General is COLLAPSED on open. An accordion beats a sidebar here
  // because the sections are of wildly different heights and an operator
  // usually came to change exactly one thing.

  openSections = $state<Record<string, boolean>>({ general: true });
  toggleSection = (id: string) => (this.openSections[id] = !this.openSections[id]);

  /** Known preset names for the policy form's preset check. Static and small;
   *  a failure degrades to server-side validation only. */
  presetNames = $state<string[]>([]);
  async #loadPresets() {
    try {
      this.presetNames = (await listPresets()).presets.map((p) => p.name);
    } catch {
      this.presetNames = [];
    }
  }

  policyErrors = $derived(
    this.dialog
      ? validatePolicyForm(this.dialog.policyForm, { knownPresets: this.presetNames, stored: this.dialog.storedPolicy })
      : {},
  );
  /** Stored, unedited values the client check would refuse: shown, not blocking. */
  policyWarns = $derived(this.dialog ? policyWarnings(this.dialog.policyForm, this.dialog.storedPolicy) : {});
  policyDraft = $derived(
    this.dialog ? buildPolicyDoc(this.dialog.policyForm, this.dialog.policyPassthrough) : {},
  );
  unknownKeys = $derived(this.dialog ? unknownPolicyKeys(this.dialog.storedPolicy) : []);
  unparsedKeys = $derived(
    this.dialog ? unparsedPolicyKeys(this.dialog.storedPolicy, this.dialog.policyForm) : [],
  );

  /** Number of policy keys this group will contribute to the merge. `0` is a
   *  perfectly good answer (a settings-only group) and reads better than a
   *  blank. */
  policyKeyCount = $derived(Object.keys(this.policyDraft).length);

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
  shadowedKeys = $derived.by<{ key: string; by: string }[]>(() => {
    // Bound to a local so the null-narrowing survives into the callbacks below.
    const d = this.dialog;
    if (!d) return [];
    const draftId = d.id ?? "__draft__";
    const layers: ConfigLayer[] = [
      ...this.groups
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
        policy: this.policyDraft,
      },
    ];
    const merged = mergeDocuments(layers);
    return Object.keys(this.policyDraft)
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
  setBoolMode(key: string, mode: string) {
    if (!this.dialog) return;
    if (mode === "") this.dialog.policyForm[key] = { set: false, value: this.dialog.policyForm[key]?.value ?? "" };
    else this.dialog.policyForm[key] = { set: true, value: mode };
  }
  setExplicit(key: string, on: boolean) {
    if (!this.dialog) return;
    this.dialog.policyForm[key] = { set: on, value: this.dialog.policyForm[key]?.value ?? "" };
  }
  setPolicyValue(key: string, value: string) {
    if (!this.dialog) return;
    this.dialog.policyForm[key] = { set: true, value };
  }
  boolMode = (key: string): string => {
    const s = this.dialog?.policyForm[key];
    return s?.set ? s.value : "";
  };

  // --- raw JSON escape hatch (extra="allow" keys) ----------------------------
  // The pane shows the policy section the fields build RIGHT NOW (derived, so
  // it follows every form edit). Typing in it starts a raw draft that stays
  // until Apply (loaded into the fields) or Discard; a pending draft counts
  // toward the dialog's `dirty` and blocks Save, so it is never silently
  // dropped nor silently sent.
  rawOpen = $state(false);
  rawEdit = $state<string | null>(null);
  rawError = $state("");
  rawLive = $derived(JSON.stringify(this.policyDraft, null, 2));
  rawText = $derived(this.rawEdit ?? this.rawLive);
  rawPending = $derived(this.rawEdit !== null && this.rawEdit !== this.rawLive);

  openRaw = () => {
    this.rawOpen = !this.rawOpen;
    this.rawError = "";
  }
  discardRaw = () => {
    this.rawEdit = null;
    this.rawError = "";
  }
  applyRaw = () => {
    if (!this.dialog) return;
    this.rawError = "";
    let parsed: unknown;
    try {
      parsed = JSON.parse(this.rawText);
    } catch (e) {
      this.rawError = `Not valid JSON: ${errorMessage(e)}`;
      return;
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      this.rawError = "The policy section must be a JSON object.";
      return;
    }
    const doc = parsed as AgentPolicyDoc;
    this.dialog.policyForm = formFromDoc(doc);
    this.dialog.policyPassthrough = passthroughFromDoc(doc, this.dialog.policyForm);
    this.rawEdit = null; // the pane follows the fields again
  }

  // --- phased rollout (dialog footer) ----------------------------------------
  // Publishing with tiers leaves `current_version` alone: uncovered agents keep
  // the old document and each tier widens the hash-bucket share that receives
  // the new one. Cancelling mid-flight therefore ROLLS BACK the covered agents.
  rolloutOpen = $state(false);
  tiers = $state<RolloutTier[]>([]);
  rolloutStartsAt = $state("");
  tierError = $derived(this.rolloutOpen ? validateTiers(this.tiers) : null);

  openRollout = () => {
    this.rolloutOpen = true;
    if (!this.tiers.length) {
      // A sane default an operator can accept as-is: a small first wave, a half
      // fleet an hour later, everyone an hour after that.
      const untouched = this.#rolloutKey() === this.#rolloutBaseline;
      this.tiers = [
        { percent: 10, delay_minutes: 0 },
        { percent: 50, delay_minutes: 60 },
        { percent: 100, delay_minutes: 60 },
      ];
      // Seeding the default is not an edit: only a change to it is dirty.
      if (untouched) this.#rolloutBaseline = this.#rolloutKey();
    }
  }
  addTier = () => {
    if (this.tiers.length >= MAX_ROLLOUT_TIERS) return;
    const last = this.tiers[this.tiers.length - 1];
    this.tiers = [
      ...this.tiers,
      { percent: Math.min(100, (last?.percent ?? 0) + 25), delay_minutes: 60 },
    ];
  }

  // --- version history (in-dialog view) --------------------------------------
  historyView = $state(false);
  historyRows = $state<ConfigVersionOut[]>([]);
  historyLoading = $state(false);
  historyError = $state("");
  historyOpenSeq = $state<number | null>(null);

  openHistory = async () => {
    if (!this.dialog?.id) return;
    this.historyView = true;
    this.historyOpenSeq = null;
    this.historyLoading = true;
    this.historyError = "";
    try {
      this.historyRows = await listConfigGroupHistory(this.dialog.id, 20);
    } catch (e) {
      this.historyError = errorMessage(e);
    } finally {
      this.historyLoading = false;
    }
  }

  async restoreVersion(v: ConfigVersionOut) {
    if (!this.dialog?.id) return;
    const ok = await confirm({
      title: `Restore version ${v.version} of "${this.dialog.name}"?`,
      message:
        "It is copied forward as a NEW version and published IMMEDIATELY — " +
        "reverting a bad configuration should not wait behind a rollout, so " +
        "any live rollout for this group is cancelled and the agents it had " +
        "already covered fall back with everyone else. Unsaved edits in this " +
        "dialog are discarded.",
      confirmLabel: "Restore and publish",
    });
    // The dialog may have been closed while the confirm was up.
    if (!ok || !this.dialog?.id) return;
    this.dialogBusy = true;
    this.dialogError = "";
    try {
      const g = await rollbackConfigGroup(this.dialog.id, v.version);
      this.historyView = false;
      this.openEdit(g); // re-seed the form from what is now stored
      this.invalidateEffective();
      await this.refresh();
    } catch (e) {
      this.dialogError = errorMessage(e);
    } finally {
      this.dialogBusy = false;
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
  collectorEditor = $state<CollectorEditor>({ mode: "loading" });
  collectorAdd = $state("");
  collectorAddError = $state("");
  /** A set inventory field writes the block regardless of the explicit tick. */
  invForced = $derived(
    this.dialog ? inventoryNonDefault(this.dialog, collectorsToSave(this.collectorEditor, this.dialog.collectorsText)) : false,
  );

  // Guards against a slow response for a dialog the operator already closed
  // landing on top of the next one's (which would merge the WRONG group's
  // stored names, i.e. write group A's collectors into group B).
  #collectorReq = 0;

  async loadCollectorCatalogue(stored: string[]) {
    const req = ++this.#collectorReq;
    this.collectorEditor = { mode: "loading" };
    this.collectorAdd = "";
    this.collectorAddError = "";
    try {
      const catalogue = await listInventoryCollectors();
      if (req !== this.#collectorReq) return;
      this.collectorEditor = collectorEditorFromFetch(stored, { ok: true, catalogue });
    } catch (e) {
      if (req !== this.#collectorReq) return;
      this.collectorEditor = collectorEditorFromFetch(stored, {
        ok: false,
        error: errorMessage(e),
      });
    }
  }

  setCollector(name: string, checked: boolean) {
    if (this.collectorEditor.mode !== "list") return;
    this.collectorEditor = {
      mode: "list",
      choices: toggleCollector(this.collectorEditor.choices, name, checked),
    };
  }

  addCollector = () => {
    if (this.collectorEditor.mode !== "list") return;
    const res = addCollectorName(this.collectorEditor.choices, this.collectorAdd);
    this.collectorAddError = res.error;
    if (res.error) return;
    this.collectorEditor = { mode: "list", choices: res.choices };
    this.collectorAdd = "";
  }


  /** Reset every piece of dialog-adjacent state, so reopening never inherits
   *  the previous group's accordion, tier draft, history page or raw JSON. */
  resetDialogChrome() {
    this.dialogError = "";
    this.dialogConflict = null;
    this.openSections = { general: true };
    this.rolloutOpen = false;
    this.tiers = [];
    this.rolloutStartsAt = "";
    this.historyView = false;
    this.historyRows = [];
    this.historyOpenSeq = null;
    this.historyError = "";
    this.rawOpen = false;
    this.rawEdit = null;
    this.rawError = "";
  }

  openCreate = () => {
    this.resetDialogChrome();
    this.advancedOpen = false;
    this.dialog = blankGroupForm();
    this.markDialogClean([]);
    void this.loadCollectorCatalogue([]);
  }

  /** Fill the dialog from one group response (the list row, a PATCH/rollback
   *  response or a fresh GET): its `latest_version` becomes `if_version`. */
  openEdit(g: ConfigGroupOut) {
    this.resetDialogChrome();
    const form = groupToForm(g);
    this.advancedOpen = form.permsConfigured;
    this.dialog = form;
    const stored = g.settings?.inventory?.collectors ?? [];
    this.markDialogClean(stored);
    // The STORED names drive the merge: any of them the catalogue does not know
    // comes back as a ticked "unrecognised" row, so an edit can never drop it.
    void this.loadCollectorCatalogue(stored);
  }


  /** Publish the dialog. `mode` picks the publication strategy:
   *   - "now": the new version becomes `current_version` and every member gets
   *     it on its next poll;
   *   - "rollout": `current_version` stays put and the new version reaches the
   *     fleet through the tier schedule (server 422s if nothing actually
   *     changed — a rollout of an identical document would never finish
   *     meaning anything). */
  async saveGroup(mode: "now" | "rollout" = "now", supersede = false) {
    if (!this.dialog) return;
    if (!this.dialog.name.trim()) {
      this.dialogError = "Name is required.";
      return;
    }
    if (Object.keys(this.policyErrors).length) {
      this.dialogError = "Fix the highlighted policy fields first.";
      return;
    }
    if (mode === "rollout") {
      const err = this.tierError ?? validateTiers(this.tiers);
      if (err) {
        this.dialogError = err;
        return;
      }
    }
    // Mirror the server bound so a typo doesn't cost a round trip.
    if (
      this.dialog.permsConfigured &&
      this.dialog.auditConfigured &&
      (!Number.isInteger(this.dialog.auditRetain) ||
        this.dialog.auditRetain < 1 ||
        this.dialog.auditRetain > MAX_RETAIN_SNAPSHOTS)
    ) {
      this.dialogError = `Audit "retain snapshots" must be a whole number from 1 to ${MAX_RETAIN_SNAPSHOTS}.`;
      return;
    }
    const collectors = collectorsToSave(this.collectorEditor, this.dialog.collectorsText);
    if (collectors.length > MAX_COLLECTORS) {
      this.dialogError = `At most ${MAX_COLLECTORS} inventory collectors can be selected (${collectors.length} selected).`;
      return;
    }
    // Only when the inventory block is written; a stray value in the dimmed
    // section must not block an unrelated edit.
    if (
      emitsInventory(this.dialog, collectors) &&
      this.dialog.invMaxEntries !== null &&
      intOrNull(this.dialog.invMaxEntries, INV_MAX_ENTRIES) === null
    ) {
      this.dialogError = `Inventory "max entries per run" must be a whole number from ${INV_MAX_ENTRIES.min.toLocaleString()} to ${INV_MAX_ENTRIES.max.toLocaleString()}, or blank for the agent default.`;
      return;
    }
    if (this.rawPending) {
      this.dialogError = "The raw policy JSON has edits that are not applied — Apply them to the fields, or Discard them, first.";
      return;
    }
    const body = groupSaveBody(this.dialog, {
      collectors,
      mode,
      tiers: this.tiers,
      startsAt: this.rolloutStartsAt ? new Date(this.rolloutStartsAt).toISOString() : null,
      supersede,
    });
    // "Save & apply now" on a group with members hands the new version to all
    // of them on their next poll — the rollout path has its own schedule, and
    // the supersede path already asked.
    if (body.kind === "update" && body.publishes && mode === "now" && !supersede && this.dialog.memberCount > 0) {
      const n = this.dialog.memberCount;
      const ok = await confirm({
        title: `Publish "${this.dialog.name.trim()}" now?`,
        message:
          `A new version applies immediately to ${n} agent${n === 1 ? "" : "s"} ` +
          `(${this.dialog.isSystem ? "the whole fleet" : "every member"}) on their next poll, about a minute. ` +
          "Use a phased rollout to reach them in tiers instead.",
        confirmLabel: `Apply to ${n} agent${n === 1 ? "" : "s"}`,
      });
      if (!ok || !this.dialog) return;
    }
    this.dialogBusy = true;
    this.dialogError = "";
    this.dialogConflict = null;
    this.conflictMode = mode;
    try {
      if (body.kind === "create") await createConfigGroup(body.body);
      else await updateConfigGroup(this.dialog.id!, body.body);
      this.dialog = null;
      this.invalidateEffective();
      await this.refresh();
    } catch (e) {
      // 409 version_conflict / rollout_active get an action beside Save; the
      // rest (422 unknown key / bad regex / bad cron / bad tiers / no document
      // change for a rollout, 409 duplicate name or Global's fixed fields,
      // 413) show the server's sentence.
      this.dialogConflict = groupConflict(e);
      if (!this.dialogConflict) this.dialogError = errorMessage(e);
    } finally {
      this.dialogBusy = false;
    }
  }

  /** The 409 rollout_active way out: cancel the live rollout and publish this
   *  draft, in one transaction, after saying what that does. */
  async supersedeAndPublish(mode: "now" | "rollout") {
    if (!this.dialog || this.dialogConflict?.kind !== "rollout") return;
    const c = this.dialogConflict;
    const ok = await confirm({
      title: "Cancel the rollout and publish?",
      message:
        `The live rollout of version ${c.targetVersion ?? "?"} stops, and the agents it had ` +
        "already covered fall back with everyone else. This draft is then published " +
        (mode === "rollout" ? "behind its own tiers." : "to every member at once."),
      confirmLabel: "Cancel rollout and publish",
      tone: "danger",
    });
    if (!ok || !this.dialog) return;
    await this.saveGroup(mode, true);
  }

  /** The 409 version_conflict way out: refetch the group and refill the
   *  editor — discarding local edits only after the operator agrees. */
  reloadDialogGroup = async () => {
    if (!this.dialog?.id) return;
    if (this.dialogDirty()) {
      const ok = await confirm({
        title: "Discard your edits and reload?",
        message:
          "The form is refilled with what is stored now, so your unsaved changes here are lost. " +
          "Note them down first if you want to re-apply them on top.",
        confirmLabel: "Discard and reload",
        tone: "danger",
      });
      if (!ok || !this.dialog?.id) return;
    }
    const id = this.dialog.id;
    this.dialogBusy = true;
    this.dialogError = "";
    try {
      const g = await getConfigGroup(id);
      if (this.dialog?.id !== id) return; // closed or switched while loading
      this.openEdit(g);
      this.invalidateEffective();
      await this.refresh();
    } catch (e) {
      this.dialogError = errorMessage(e);
    } finally {
      this.dialogBusy = false;
    }
  }

  async removeGroup(g: ConfigGroupOut) {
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
    this.groupErr[g.id] = "";
    try {
      await deleteConfigGroup(g.id);
      this.invalidateEffective();
      await this.refresh();
    } catch (e) {
      this.groupErr[g.id] = errorMessage(e);
    }
  }

  // --- priority reordering (groups table) ------------------------------------
  // One POST of the complete non-system order (the server renumbers inside one
  // transaction, so ties and a third group's number can never decide the
  // result). Arrows rather than a drag handle: no DnD dependency. Deliberately
  // NOT confirm()-guarded — it is a one-click-reversible move whose result is
  // visible in the row order immediately, and a prompt per arrow press would
  // make reordering unusable.
  reordering = $state(false);
  /** Global is pinned at priority 0 and is never part of the movable run. */
  reorderable = $derived(this.groups.filter((g) => !g.is_system));

  async reorderGroup(g: ConfigGroupOut, dir: -1 | 1) {
    const ids = reorderedIds(this.groups, g.id, dir);
    if (!ids) return;
    this.reordering = true;
    this.reorderErr[g.id] = "";
    try {
      await reorderConfigGroups(ids);
    } catch (e) {
      // A 422 (the list moved under us: a group was added or deleted) says
      // why in plain words; the refresh below shows the real order.
      this.reorderErr[g.id] = `reorder ${g.name}: ${errorMessage(e)}`;
    } finally {
      this.invalidateEffective();
      await this.refresh();
      this.reordering = false;
    }
  }

  // --- live rollouts card ----------------------------------------------------
  rolloutBusy = $state<Record<string, boolean>>({});

  /** One table for both kinds of live rollout: configuration rollouts first,
   *  then phased binary releases, each row tagged with its kind. */
  rolloutRows = $derived<RolloutRow[]>([
    ...this.rollouts.map((r) => ({ kind: "config" as const, key: `config:${r.id}`, r })),
    ...this.relRollouts.map((r) => ({ kind: "release" as const, key: `release:${r.id}`, r })),
  ]);

  async promoteRollout(r: RolloutOut) {
    const ok = await confirm({
      title: `Promote "${r.group_name}" to the next tier now?`,
      message:
        `Version ${r.target_version} immediately reaches the next tier's share ` +
        "of the fleet instead of waiting out the configured delay. This cannot " +
        "be un-promoted — a tier only ever widens.",
      confirmLabel: "Promote now",
    });
    if (!ok) return;
    this.rolloutBusy[r.id] = true;
    this.rolloutErr[r.id] = "";
    try {
      await promoteConfigRollout(r.id);
      this.invalidateEffective();
      await this.refresh();
    } catch (e) {
      this.rolloutErr[r.id] = `promote ${r.group_name}: ${errorMessage(e)}`;
      await this.refresh();
    } finally {
      this.rolloutBusy[r.id] = false;
    }
  }

  async cancelRollout(r: RolloutOut) {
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
    this.rolloutBusy[r.id] = true;
    this.rolloutErr[r.id] = "";
    try {
      await cancelConfigRollout(r.id);
      this.invalidateEffective();
      await this.refresh();
    } catch (e) {
      this.rolloutErr[r.id] = `cancel ${r.group_name}: ${errorMessage(e)}`;
      await this.refresh();
    } finally {
      this.rolloutBusy[r.id] = false;
    }
  }
}

/** Context key for the Agents controller; use `agentsContext` for typed access. */
export const AGENTS_CTX: unique symbol = Symbol("agents-controller");

/** Typed context key for the Agents controller (set once by the page). */
export const agentsContext = {
  set: (c: AgentsController): AgentsController => setContext(AGENTS_CTX, c),
  get: (): AgentsController => getContext<AgentsController>(AGENTS_CTX),
};

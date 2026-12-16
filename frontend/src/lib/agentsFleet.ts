// Agents page fleet table (P8 Task 8): the pure rules behind the registered-
// agents table and its expanded rows. DOM-free, so they are Node-tested.
//
//  - online/last seen: the server's `online` flag (same threshold as the fleet
//    tiles), and relative times against a ticking clock the page owns (I17);
//  - commands are offered only to `active` agents (M21);
//  - the effective-config cache is invalidated per agent or wholesale, and a
//    load that started before an invalidation must not land (I18);
//  - the purge cascade is offered on the `agent_owns_data` code (M22);
//  - per-agent command history rows and the keyset head merge (I21);
//  - the agents-table paging offsets and the id-list checkbox edits (P9 4a);
//  - what a refresh loads per sub: partsForSub / refreshParts (P9 4b), and
//    per-part loaded/error state: runParts / sectionStatus (P10 ruling 15).

import type { AgentCommandOut, AgentStatus } from "./api";
import type { AgentsSub } from "./routes";
import { ApiError, errorCode, errorMessage } from "./apiErrors.ts";
import { fmtDateTime, relTime } from "./format.ts";
import type { Tone } from "./ui/tone.ts";

/** "online" / "offline" for an active agent; "idle" for a pending or revoked
 *  one, which is expected to be offline and is rendered muted. */
export type OnlineState = "online" | "offline" | "idle";

export function onlineState(a: { status: AgentStatus | string; online?: boolean }): OnlineState {
  if (a.online) return "online";
  return a.status === "active" ? "offline" : "idle";
}

/** Is an agent still calling in? For lists that only know its enrolment status and
 *  last contact (it polls about once a minute). */
export function liveness(
  status: string | null,
  lastSeen: string | null,
  now: number,
): { label: string; tone: "ok" | "warn" | "danger" | "neutral" } {
  if (status !== "active") return { label: status ?? "unknown", tone: status === "revoked" ? "danger" : "neutral" };
  const age = lastSeen ? now - Date.parse(lastSeen) : Infinity;
  if (age < 5 * 60_000) return { label: "online", tone: "ok" };
  if (age < 24 * 3_600_000) return { label: "not responding", tone: "warn" };
  return { label: "offline", tone: "danger" };
}

/** The warning for an agent's certificate, from its own last report; null when all
 *  is well. A certificate with little time left is normal (that is when it is
 *  renewed), so only a failing renewal or a lapsed certificate counts. */
export function certWarning(
  health: Record<string, unknown> | null | undefined,
  online: boolean,
  now: number,
): { label: string; tone: "warn" | "danger"; title: string } | null {
  const raw = health?.cert_not_after;
  const end = typeof raw === "string" ? Date.parse(raw) : NaN;
  if (Number.isNaN(end)) return null;
  const failing = typeof health?.cert_renew_failing_since === "string";
  if (end <= now && !online) {
    return {
      label: "certificate expired",
      tone: "danger",
      title:
        `This agent's certificate expired ${fmtDateTime(raw as string)} and it has not been heard from since. ` +
        "A running agent renews it by itself when it can reach the certificate server. If it stays offline, run " +
        "\"filearr-agent reissue\" on that machine.",
    };
  }
  if (!failing) return null;
  const why = typeof health?.cert_renew_error === "string" ? ` Last error: ${health.cert_renew_error}` : "";
  return {
    label: "certificate not renewing",
    tone: "warn",
    title:
      `This agent cannot renew its certificate, which expires ${fmtDateTime(raw as string)}. ` +
      `After that it goes offline. Check that it can reach the certificate server.${why}`,
  };
}

/** The version this agent installed and then undid, with the reason. */
export function rejectedUpdate(
  health: Record<string, unknown> | null | undefined,
): { version: string; reason: string } | null {
  const r = health?.update_rejected as Record<string, unknown> | null | undefined;
  if (!r || typeof r !== "object" || typeof r.version !== "string") return null;
  return { version: r.version, reason: typeof r.reason === "string" ? r.reason : "" };
}

/** The relative "last seen" text, against the page's ticking `now`. */
export function lastSeenText(iso: string | null, now: number): string {
  return iso ? relTime(iso, now) : "never";
}

/** Which controls an agent row offers: commands for an active agent, a
 *  "waiting for first check-in" note for a pending one (its commands would sit
 *  queued, and the server refuses them with 409 agent_pending), none for a
 *  revoked one. */
export type ActionGate = "actions" | "pending" | "none";

export function actionGate(status: AgentStatus | string): ActionGate {
  if (status === "active") return "actions";
  if (status === "pending") return "pending";
  return "none";
}

/** The cache without `agentId`'s entry, or empty when no id is given. */
export function invalidated<T>(cache: Record<string, T>, agentId?: string): Record<string, T> {
  if (agentId === undefined) return {};
  if (!(agentId in cache)) return cache;
  const { [agentId]: _drop, ...rest } = cache;
  return rest;
}

/** Invalidation epochs: take a token when a load starts, and drop its result
 *  if `current` says an invalidation (of that agent, or of all) happened since. */
export function createEpochs() {
  let all = 0;
  const per = new Map<string, number>();
  const token = (id: string): string => `${all}:${per.get(id) ?? 0}`;
  return {
    token,
    current: (id: string, t: string): boolean => token(id) === t,
    invalidate(id?: string) {
      if (id === undefined) all++;
      else per.set(id, (per.get(id) ?? 0) + 1);
    },
  };
}

/** The error text for a row action. A structured refusal (`{code, message}`,
 *  e.g. agent_pending) is always shown as the server wrote it; `busy409`
 *  explains a plain 409, which is a single-run guard ("already queued"). */
export function actionErrorText(e: unknown, busy409: string): string {
  if (errorCode(e)) return errorMessage(e);
  if (e instanceof ApiError && e.status === 409) return busy409;
  return errorMessage(e);
}

export type PurgeCascadeOffer = {
  message: string;
  libraries: number;
  items: number;
  /** The confirm's question, with the counts. */
  detail: string;
};

const plural = (n: number, one: string, many: string) =>
  `${n.toLocaleString("en-US")} ${n === 1 ? one : many}`;

/** A hard delete refused because the agent still owns libraries/items: the
 *  cascade (delete_libraries=true) is offered. Keyed on the code only. */
export function purgeCascadeOffer(e: unknown): PurgeCascadeOffer | null {
  if (errorCode(e) !== "agent_owns_data" || !(e instanceof ApiError)) return null;
  const d = e.detail as { library_count?: unknown; item_count?: unknown };
  const libraries = typeof d.library_count === "number" ? d.library_count : 0;
  const items = typeof d.item_count === "number" ? d.item_count : 0;
  return {
    message: errorMessage(e),
    libraries,
    items,
    detail:
      `Delete the agent AND its ${plural(libraries, "library", "libraries")} ` +
      `(${plural(items, "item", "items")}, scan history included)?`,
  };
}

// --- command history (I21) ----------------------------------------------------

/** How many commands an expanded row shows per page (ruling 8). */
export const COMMAND_HISTORY_LIMIT = 20;

const KIND_LABELS: Record<string, string> = {
  stat_check: "stat check",
  rehash_check: "re-hash check",
  stage_upload: "stage upload",
  inventory: "inventory",
  self_update: "update",
  suspend: "suspend",
  agent_maintenance: "maintenance",
  reextract: "re-extract",
  reconcile: "reconcile",
  rehash_sweep: "re-hash sweep",
};

const STATES: Record<string, { label: string; tone: Tone }> = {
  pending: { label: "queued", tone: "neutral" },
  picked_up: { label: "running", tone: "info" },
  done: { label: "done", tone: "ok" },
  failed: { label: "failed", tone: "danger" },
  expired: { label: "expired", tone: "warn" },
  cancelled: { label: "cancelled", tone: "neutral" },
};

export type CommandRow = {
  id: string;
  kind: string;
  state: string;
  tone: Tone;
  created: string;
  finished: string;
  reason: string;
  cancellable: boolean;
};

function resultReason(r: Record<string, unknown> | null): string {
  if (!r) return "";
  for (const k of ["error", "reason"]) {
    const v = r[k];
    if (typeof v === "string" && v.trim()) return v.trim();
  }
  return "";
}

export function commandRow(c: AgentCommandOut): CommandRow {
  const st = STATES[c.status] ?? { label: c.status, tone: "neutral" as Tone };
  let reason = "";
  if (c.status === "failed") {
    reason = resultReason(c.result) || "The agent reported a failure without a reason.";
  } else if (c.status === "expired") {
    reason = resultReason(c.result) || "Expired before the agent picked it up.";
  }
  // suspend carries its direction in the payload.
  let kind = KIND_LABELS[c.kind] ?? c.kind;
  if (c.kind === "suspend" && c.payload?.suspended === false) kind = "resume";
  return {
    id: c.id,
    kind,
    state: st.label,
    tone: st.tone,
    created: fmtDateTime(c.created_at),
    finished: fmtDateTime(c.completed_at),
    reason,
    cancellable: c.status === "pending",
  };
}

/** Merge a freshly fetched newest-first head page into the loaded list. The
 *  head replaces everything at or above its oldest id; older pages loaded with
 *  the keyset cursor stay. A FULL head that does not reach the loaded list
 *  means there may be a gap between them, so the older pages are dropped. */
export function mergeCommandHead(
  loaded: AgentCommandOut[],
  head: AgentCommandOut[],
  limit: number = COMMAND_HISTORY_LIMIT,
): AgentCommandOut[] {
  if (!head.length) return [];
  const oldest = head[head.length - 1].id;
  const rest = loaded.filter((c) => c.id < oldest);
  if (head.length >= limit && rest.length && !loaded.some((c) => c.id === oldest)) return head;
  return [...head, ...rest];
}

// --- what a refresh loads (P9 ruling 5) -----------------------------------------

/** "poll" = the plain 15 s tick; "full" = a forced refresh after a mutation (or
 *  the first load / the Refresh button); "switch" = the sub just changed, so
 *  its parts load at once instead of waiting for the next tick. */
export type RefreshKind = "poll" | "full" | "switch";
export type RefreshPart = "agents" | "summary" | "rollouts" | "sweeps" | "expanded" | "tokens" | "groups";

/** Every part, in load order (a full refresh loads them all). */
export const ALL_PARTS: readonly RefreshPart[] = ["agents", "summary", "rollouts", "sweeps", "expanded", "tokens", "groups"];

// What each sub's markup reads, so its poll keeps it current. Groups feed the
// fleet table's Config groups column and the membership checkboxes, the
// enrollment group pickers and the dialog's merge preview; live rollouts feed
// the dialog's "a rollout is live" warning (opened from Groups); the agents
// page feeds the release rollout's offerable versions.
const SUB_PARTS: Record<AgentsSub, readonly RefreshPart[]> = {
  fleet: ["agents", "summary", "sweeps", "expanded", "groups"],
  enroll: ["tokens", "groups"],
  groups: ["rollouts", "groups"],
  rollouts: ["agents", "rollouts"],
};

/** The parts the sub `sub` renders, in load order. */
export function partsForSub(sub: AgentsSub | null): readonly RefreshPart[] {
  return sub ? SUB_PARTS[sub] : [];
}

/** The parts one refresh loads, in ALL_PARTS order. A poll and a sub switch
 *  load what the visible sub renders and nothing else — the fleet summary only
 *  on Fleet, whose tiles are the one place it is shown; a full refresh loads
 *  every part. Every run, a poll included, goes through the one gate, so a
 *  poll never lands over a mutation's forced reload. */
export function refreshParts(kind: RefreshKind, sub: AgentsSub | null): ReadonlySet<RefreshPart> {
  if (kind === "full") return new Set(ALL_PARTS);
  const want = new Set<RefreshPart>(partsForSub(sub));
  return new Set(ALL_PARTS.filter((p) => want.has(p)));
}

/** One gate, three kinds of run: a mutation `request()`s a full refresh before
 *  the forced gate call, a sub switch `requestSwitch()`es its parts, and the
 *  run that starts next `take()`s the kind (several requests before it starts
 *  collapse into one run; a full one wins over a switch). */
export function createRefreshKinds() {
  let wantFull = false;
  let wantSwitch = false;
  return {
    request() {
      wantFull = true;
    },
    requestSwitch() {
      wantSwitch = true;
    },
    take(): RefreshKind {
      const k: RefreshKind = wantFull ? "full" : wantSwitch ? "switch" : "poll";
      wantFull = false;
      wantSwitch = false;
      return k;
    },
  };
}

// --- per-part loading (P10 ruling 15) ---------------------------------------

/** What has loaded, per part: `loaded` = the part has landed at least once
 *  (its data is on screen); `errors` = the part's last load failed (a later
 *  success clears it). Immutable — the controller keeps it in `$state`. */
export type PartState = {
  readonly loaded: readonly RefreshPart[];
  readonly errors: Readonly<Partial<Record<RefreshPart, string>>>;
};

export const NO_PARTS: PartState = { loaded: [], errors: {} };

const needsRetry = (st: PartState, p: RefreshPart) => !st.loaded.includes(p) || p in st.errors;

/** The parts one run loads, in ALL_PARTS order: the kind's own parts
 *  (`refreshParts`) plus every part that has not loaded yet or whose last
 *  load failed. Before anything has loaded that is every part, so a poll or
 *  a sub switch never stands in for the first load; afterwards a failing part
 *  is retried alone, beside the normal parts — no fan-out. */
export function runParts(kind: RefreshKind, sub: AgentsSub | null, st: PartState): ReadonlySet<RefreshPart> {
  const base = refreshParts(kind, sub);
  return new Set(ALL_PARTS.filter((p) => base.has(p) || needsRetry(st, p)));
}

/** `st` with `part` landed: loaded, and its error cleared. */
export function partLoaded(st: PartState, part: RefreshPart): PartState {
  if (st.loaded.includes(part) && !(part in st.errors)) return st;
  const { [part]: _drop, ...errors } = st.errors;
  return { loaded: st.loaded.includes(part) ? st.loaded : [...st.loaded, part], errors };
}

/** `st` with `part`'s load failed: its error set; a part that loaded before
 *  stays loaded (its last good copy is still shown). */
export function partFailed(st: PartState, part: RefreshPart, message: string): PartState {
  return { loaded: st.loaded, errors: { ...st.errors, [part]: message } };
}

/** `st` without the errors of `sub`'s parts (its Alert was dismissed). A
 *  part that never loaded keeps its error: its section has nothing else to
 *  show. */
export function partsDismissed(st: PartState, sub: AgentsSub | null): PartState {
  const errors = { ...st.errors };
  for (const p of partsForSub(sub)) if (st.loaded.includes(p)) delete errors[p];
  return { loaded: st.loaded, errors };
}

/** A section's state: `ready` once every part it renders has loaded; `error`
 *  = its parts' distinct error messages (empty when none failed). The page
 *  shows the section while `ready || !error` (its own loading states cover
 *  the first load), an error block with Retry in its place while `!ready &&
 *  error`, and an Alert over the kept data while `ready && error`. */
export function sectionStatus(st: PartState, sub: AgentsSub | null): { ready: boolean; error: string } {
  const parts = partsForSub(sub);
  const msgs = [...new Set(parts.map((p) => st.errors[p]).filter((m): m is string => !!m))];
  return { ready: parts.every((p) => st.loaded.includes(p)), error: msgs.join(" · ") };
}

// --- paging and id-list editing (P9 Task 4a: moved verbatim from the page) ----

/** The offset of the last page of `total` rows (0 for an empty list). */
export function lastPageStart(total: number, size: number): number {
  return Math.max(0, (Math.ceil(total / size) - 1) * size);
}

/** The offset `delta` pages from `offset`, clamped to the first and last page. */
export function pagedOffset(offset: number, delta: number, total: number, size: number): number {
  return Math.max(0, Math.min(offset + delta * size, lastPageStart(total, size)));
}

/** A checkbox list's ids with `id` ticked (appended) or unticked (removed). */
export function toggledIds(ids: string[], id: string, on: boolean): string[] {
  return on ? [...ids, id] : ids.filter((x) => x !== id);
}

/** The same ids, in any order (a membership draft vs. what is stored). */
export function sameIds(a: string[], b: string[]): boolean {
  return [...a].sort().join("|") === [...b].sort().join("|");
}

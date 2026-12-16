// Agents page fleet table (P8 Task 8): online/last-seen from the server flag
// and a ticking clock (I17), action gating for pending agents (M21), the
// effective-config cache epochs (I18), the purge cascade keyed on the error
// code (M22), action error text that never hides a structured refusal, and
// the per-agent command history rows + keyset merge (I21).

import assert from "node:assert/strict";
import { test } from "node:test";

import type { AgentCommandOut } from "../src/lib/api";
import { ApiError } from "../src/lib/apiErrors.ts";
import {
  COMMAND_HISTORY_LIMIT,
  actionGate,
  actionErrorText,
  certWarning,
  commandRow,
  createEpochs,
  ALL_PARTS,
  createRefreshKinds,
  NO_PARTS,
  partFailed,
  partLoaded,
  partsDismissed,
  runParts,
  sectionStatus,
  invalidated,
  lastPageStart,
  lastSeenText,
  mergeCommandHead,
  onlineState,
  pagedOffset,
  partsForSub,
  purgeCascadeOffer,
  refreshParts,
  rejectedUpdate,
  sameIds,
  toggledIds,
} from "../src/lib/agentsFleet.ts";
import { SUBROUTES } from "../src/lib/routes.ts";

const NOW = Date.parse("2026-12-09T12:00:00Z");

test("onlineState trusts the server's online flag; offline matters only for active agents", () => {
  assert.equal(onlineState({ status: "active", online: true }), "online");
  assert.equal(onlineState({ status: "active", online: false }), "offline");
  // pending / revoked: expected to be offline, rendered muted.
  assert.equal(onlineState({ status: "pending", online: false }), "idle");
  assert.equal(onlineState({ status: "revoked", online: false }), "idle");
  // A last_seen_at an hour old does not matter: the server decides.
  assert.equal(onlineState({ status: "active", online: true }), "online");
});

test("lastSeenText moves with the supplied clock", () => {
  const seen = "2026-12-09T11:58:00Z";
  assert.equal(lastSeenText(seen, NOW), "2 min ago");
  assert.equal(lastSeenText(seen, NOW + 10 * 60_000), "12 min ago");
  assert.equal(lastSeenText(null, NOW), "never");
});

test("actionGate: commands only for active agents", () => {
  assert.equal(actionGate("active"), "actions");
  assert.equal(actionGate("pending"), "pending");
  assert.equal(actionGate("revoked"), "none");
});

test("invalidated drops one agent or all of them", () => {
  const cache = { a: 1, b: 2 };
  assert.deepEqual(invalidated(cache, "a"), { b: 2 });
  assert.deepEqual(invalidated(cache), {});
  assert.deepEqual(cache, { a: 1, b: 2 }, "input untouched");
  assert.deepEqual(invalidated(cache, "zzz"), { a: 1, b: 2 });
});

test("epochs: a load started before an invalidation is stale", () => {
  const ep = createEpochs();
  const t1 = ep.token("a");
  assert.equal(ep.current("a", t1), true);
  ep.invalidate("b");
  assert.equal(ep.current("a", t1), true, "another agent's invalidation is irrelevant");
  ep.invalidate("a");
  assert.equal(ep.current("a", t1), false);
  const t2 = ep.token("a");
  ep.invalidate(); // all
  assert.equal(ep.current("a", t2), false);
  assert.equal(ep.current("a", ep.token("a")), true);
});

const ownsData = () =>
  new ApiError(
    409,
    JSON.stringify({
      detail: {
        code: "agent_owns_data",
        message: "agent owns replicated data (2 library(ies), 1500 item(s)) — revoke it instead",
        library_count: 2,
        item_count: 1500,
      },
    }),
  );

test("purgeCascadeOffer keys on the code and carries the counts", () => {
  const o = purgeCascadeOffer(ownsData());
  assert.ok(o);
  assert.equal(o.libraries, 2);
  assert.equal(o.items, 1500);
  assert.match(o.message, /replicated data/);
  assert.equal(o.detail, "Delete the agent AND its 2 libraries (1,500 items, scan history included)?");
});

test("purgeCascadeOffer ignores text that merely mentions replicated data", () => {
  const plain = new ApiError(409, JSON.stringify({ detail: "agent owns replicated data" }));
  assert.equal(purgeCascadeOffer(plain), null);
  assert.equal(purgeCascadeOffer(new Error("replicated data")), null);
  const one = new ApiError(
    409,
    JSON.stringify({ detail: { code: "agent_owns_data", message: "m", library_count: 1, item_count: 1 } }),
  );
  assert.equal(purgeCascadeOffer(one)?.detail, "Delete the agent AND its 1 library (1 item, scan history included)?");
});

test("actionErrorText: a structured refusal wins over the plain 409 explanation", () => {
  const pending = new ApiError(
    409,
    JSON.stringify({ detail: { code: "agent_pending", message: "This agent has not finished enrolling.", agent_id: "x" } }),
  );
  assert.equal(actionErrorText(pending, "busy"), "This agent has not finished enrolling.");
  const plain409 = new ApiError(409, JSON.stringify({ detail: "reconcile already queued" }));
  assert.equal(actionErrorText(plain409, "busy"), "busy");
  const e500 = new ApiError(500, "boom");
  assert.equal(actionErrorText(e500, "busy"), "The server returned an error (500).");
});

const cmd = (o: Partial<AgentCommandOut>): AgentCommandOut => ({
  id: "c1",
  agent_id: "a1",
  kind: "reextract",
  item_id: null,
  payload: {},
  status: "pending",
  attempts: 0,
  created_at: "2026-12-09T11:00:00Z",
  updated_at: "2026-12-09T11:00:00Z",
  expires_at: "2026-12-10T11:00:00Z",
  picked_up_at: null,
  completed_at: null,
  result: null,
  requested_by: null,
  ...o,
});

test("commandRow: queued is cancellable, finished shows its time", () => {
  const q = commandRow(cmd({}));
  assert.equal(q.kind, "re-extract");
  assert.equal(q.state, "queued");
  assert.equal(q.tone, "neutral");
  assert.equal(q.cancellable, true);
  assert.equal(q.finished, "—");
  assert.equal(q.reason, "");
  assert.ok(q.created.length > 1 && q.created !== "—");

  const done = commandRow(cmd({ status: "done", kind: "self_update", completed_at: "2026-12-09T11:05:00Z" }));
  assert.equal(done.kind, "update");
  assert.equal(done.state, "done");
  assert.equal(done.tone, "ok");
  assert.equal(done.cancellable, false);
  assert.notEqual(done.finished, "—");

  const running = commandRow(cmd({ status: "picked_up", kind: "agent_maintenance" }));
  assert.equal(running.kind, "maintenance");
  assert.equal(running.state, "running");
  assert.equal(running.tone, "info");
  assert.equal(running.cancellable, false);
});

test("commandRow: failure reason from result.error, else a default per state", () => {
  const f = commandRow(cmd({ status: "failed", result: { error: "reconcile unavailable on this agent build" } }));
  assert.equal(f.tone, "danger");
  assert.equal(f.reason, "reconcile unavailable on this agent build");
  const capped = commandRow(cmd({ status: "failed", result: { error: "max_delivery_attempts", attempts: 5 } }));
  assert.equal(capped.reason, "max_delivery_attempts");
  const bare = commandRow(cmd({ status: "failed", result: null }));
  assert.equal(bare.reason, "The agent reported a failure without a reason.");
  const exp = commandRow(cmd({ status: "expired" }));
  assert.equal(exp.tone, "warn");
  assert.equal(exp.reason, "Expired before the agent picked it up.");
  const unknown = commandRow(cmd({ kind: "future_kind" as AgentCommandOut["kind"] }));
  assert.equal(unknown.kind, "future_kind");
  assert.equal(commandRow(cmd({ kind: "suspend", payload: { suspended: false } })).kind, "resume");
  assert.equal(commandRow(cmd({ kind: "suspend", payload: { suspended: true } })).kind, "suspend");
});

test("mergeCommandHead: the fresh head replaces the top, older pages stay", () => {
  // ids are uuidv7 → lexicographic = time order; newest first.
  const older = [cmd({ id: "05" }), cmd({ id: "04" }), cmd({ id: "03" }), cmd({ id: "02" })];
  const head = [cmd({ id: "07" }), cmd({ id: "06" }), cmd({ id: "05", status: "done" })];
  const merged = mergeCommandHead(older, head);
  assert.deepEqual(merged.map((c) => c.id), ["07", "06", "05", "04", "03", "02"]);
  assert.equal(merged[2].status, "done", "the head's copy wins");
  assert.deepEqual(mergeCommandHead([], head).map((c) => c.id), ["07", "06", "05"]);
  assert.deepEqual(mergeCommandHead(older, []).map((c) => c.id), []);
  assert.equal(COMMAND_HISTORY_LIMIT, 20);
});

test("mergeCommandHead: a full head with no overlap drops the older pages (gap)", () => {
  const older = [cmd({ id: "02" }), cmd({ id: "01" })];
  const head = [cmd({ id: "09" }), cmd({ id: "08" })];
  assert.deepEqual(mergeCommandHead(older, head, 2).map((c) => c.id), ["09", "08"]);
  // Not full: the head is everything newer, so nothing is missing in between.
  assert.deepEqual(mergeCommandHead(older, head, 3).map((c) => c.id), ["09", "08", "02", "01"]);
});

test("partsForSub: what each Agents sub renders (P9 4b), derived from its markup", () => {
  // Fleet: tiles (summary), the table (agents), its re-extract / re-hash badges
  // (sweeps), the open row (expanded) and the Config groups column and
  // membership checkboxes (groups).
  assert.deepEqual([...partsForSub("fleet")], ["agents", "summary", "sweeps", "expanded", "groups"]);
  // Enrollment: the token table and the group pickers of the mint and the
  // installer.
  assert.deepEqual([...partsForSub("enroll")], ["tokens", "groups"]);
  // Groups: the table, and the dialog's live-rollout warning (rollouts).
  assert.deepEqual([...partsForSub("groups")], ["rollouts", "groups"]);
  // Rollouts: both rollout lists, and the offerable versions (agents).
  assert.deepEqual([...partsForSub("rollouts")], ["agents", "rollouts"]);
  assert.deepEqual([...partsForSub(null)], []);
});

test("partsForSub covers every Agents sub with known parts only", () => {
  for (const sub of SUBROUTES.agents ?? []) {
    const parts = partsForSub(sub as Parameters<typeof partsForSub>[0]);
    assert.ok(parts.length > 0, sub);
    for (const p of parts) assert.ok(ALL_PARTS.includes(p), `${sub}: ${p}`);
  }
});

test("refreshParts poll: only the visible sub's parts (the summary only where Fleet shows it), in load order", () => {
  assert.deepEqual([...refreshParts("poll", "fleet")], ["agents", "summary", "sweeps", "expanded", "groups"]);
  assert.deepEqual([...refreshParts("poll", "enroll")], ["tokens", "groups"]);
  assert.deepEqual([...refreshParts("poll", "groups")], ["rollouts", "groups"]);
  assert.deepEqual([...refreshParts("poll", "rollouts")], ["agents", "rollouts"]);
  assert.deepEqual([...refreshParts("poll", null)], []);
  // Nothing outside Fleet renders the summary, so no other sub polls it.
  for (const sub of ["enroll", "groups", "rollouts"] as const) {
    assert.equal(refreshParts("poll", sub).has("summary"), false, sub);
  }
});

test("refreshParts switch: the newly visible sub's parts, as its poll", () => {
  assert.deepEqual([...refreshParts("switch", "fleet")], ["agents", "summary", "sweeps", "expanded", "groups"]);
  assert.deepEqual([...refreshParts("switch", "enroll")], ["tokens", "groups"]);
  assert.deepEqual([...refreshParts("switch", "rollouts")], ["agents", "rollouts"]);
  assert.deepEqual([...refreshParts("switch", null)], []);
});

test("refreshParts full: every part whatever the sub", () => {
  for (const sub of ["fleet", "enroll", "groups", "rollouts", null] as const) {
    assert.deepEqual([...refreshParts("full", sub)], [...ALL_PARTS]);
  }
  assert.deepEqual([...ALL_PARTS], ["agents", "summary", "rollouts", "sweeps", "expanded", "tokens", "groups"]);
});

test("refreshKinds: a requested full refresh is taken by the next run, then it is a poll again", () => {
  const k = createRefreshKinds();
  assert.equal(k.take(), "poll");
  k.request();
  k.request(); // several mutations before the trailing run: still one full run
  assert.equal(k.take(), "full");
  assert.equal(k.take(), "poll");
});

test("refreshKinds: a sub switch is taken once; a pending full refresh wins over it", () => {
  const k = createRefreshKinds();
  k.requestSwitch();
  assert.equal(k.take(), "switch");
  assert.equal(k.take(), "poll");
  k.requestSwitch();
  k.request();
  assert.equal(k.take(), "full");
  assert.equal(k.take(), "poll");
  k.request();
  k.requestSwitch();
  assert.equal(k.take(), "full");
  assert.equal(k.take(), "poll");
});

// --- per-part loading (P10 ruling 15) ---------------------------------------
// Each part tracks its own loaded flag and last error. A section renders once
// ITS parts have loaded; a failing part errors only the sections that use it
// and is retried on later runs — alone, beside the run's normal parts.

/** A first full run in which every part but `failing` landed. */
function firstLoad(failing: Partial<Record<string, string>>) {
  let st = NO_PARTS;
  for (const p of runParts("full", "fleet", st)) {
    const msg = failing[p];
    st = msg ? partFailed(st, p, msg) : partLoaded(st, p);
  }
  return st;
}

test("runParts: before anything has loaded, any run loads every part", () => {
  // A poll or a sub switch must not stand in for the first load.
  assert.deepEqual([...runParts("poll", "enroll", NO_PARTS)], [...ALL_PARTS]);
  assert.deepEqual([...runParts("switch", "fleet", NO_PARTS)], [...ALL_PARTS]);
  assert.deepEqual([...runParts("full", null, NO_PARTS)], [...ALL_PARTS]);
});

test("first load with one failing part: the other sections render", () => {
  const st = firstLoad({ tokens: "Network error" });
  assert.deepEqual(sectionStatus(st, "fleet"), { ready: true, error: "" });
  assert.deepEqual(sectionStatus(st, "groups"), { ready: true, error: "" });
  assert.deepEqual(sectionStatus(st, "rollouts"), { ready: true, error: "" });
  // Only the section that reads tokens is held, with the part's error.
  assert.deepEqual(sectionStatus(st, "enroll"), { ready: false, error: "Network error" });
  assert.deepEqual(sectionStatus(st, null), { ready: true, error: "" });
});

test("a part shared by several sections errors each of them", () => {
  const st = firstLoad({ groups: "HTTP 500" });
  for (const sub of ["fleet", "enroll", "groups"] as const) {
    assert.deepEqual(sectionStatus(st, sub), { ready: false, error: "HTTP 500" }, sub);
  }
  assert.deepEqual(sectionStatus(st, "rollouts"), { ready: true, error: "" });
});

test("one message per distinct error when several of a section's parts fail", () => {
  const st = firstLoad({ tokens: "Network error", groups: "Network error" });
  assert.equal(sectionStatus(st, "enroll").error, "Network error");
  const st2 = firstLoad({ tokens: "Timed out", groups: "HTTP 500" });
  assert.equal(sectionStatus(st2, "enroll").error, "Timed out · HTTP 500");
});

test("a poll requests only the failing part beyond the visible sub's parts", () => {
  const st = firstLoad({ tokens: "Network error" });
  assert.deepEqual([...runParts("poll", "fleet", st)], ["agents", "summary", "sweeps", "expanded", "tokens", "groups"]);
  assert.deepEqual([...runParts("switch", "rollouts", st)], ["agents", "rollouts", "tokens"]);
  assert.deepEqual([...runParts("poll", null, st)], ["tokens"]);
  // A full run is still everything.
  assert.deepEqual([...runParts("full", "fleet", st)], [...ALL_PARTS]);
});

test("no failure: the poll is exactly the sub's parts (no fan-out)", () => {
  const st = firstLoad({});
  for (const sub of ["fleet", "enroll", "groups", "rollouts", null] as const) {
    assert.deepEqual([...runParts("poll", sub, st)], [...refreshParts("poll", sub)], String(sub));
  }
});

test("recovery: the failing part lands, the section renders, the retry stops", () => {
  let st = firstLoad({ tokens: "Network error" });
  st = partLoaded(st, "tokens");
  assert.deepEqual(sectionStatus(st, "enroll"), { ready: true, error: "" });
  assert.deepEqual([...runParts("poll", "fleet", st)], [...refreshParts("poll", "fleet")]);
});

test("a later failure keeps the loaded data: the section stays ready with an error", () => {
  let st = firstLoad({});
  st = partFailed(st, "groups", "HTTP 503");
  assert.deepEqual(sectionStatus(st, "groups"), { ready: true, error: "HTTP 503" });
  // Retried by later polls, even from a sub that does not render it.
  assert.equal(runParts("poll", "rollouts", st).has("groups"), true);
  // Dismissing the sub's Alert clears its parts' errors (retries on its own poll).
  st = partsDismissed(st, "groups");
  assert.deepEqual(sectionStatus(st, "groups"), { ready: true, error: "" });
});

test("part updates are immutable (the controller stores them in $state)", () => {
  const a = NO_PARTS;
  const b = partLoaded(a, "agents");
  assert.notEqual(a, b);
  assert.deepEqual(a, NO_PARTS);
  assert.equal(partLoaded(b, "agents"), b, "no change → same object");
  // A failure after a load keeps the part loaded (its last good copy shows).
  const c = partLoaded(partFailed(b, "agents", "x"), "rollouts");
  assert.deepEqual(sectionStatus(c, "rollouts"), { ready: true, error: "x" });
});

test("lastPageStart: the offset of the final page, 0 for an empty list", () => {
  assert.equal(lastPageStart(0, 50), 0);
  assert.equal(lastPageStart(1, 50), 0);
  assert.equal(lastPageStart(50, 50), 0);
  assert.equal(lastPageStart(51, 50), 50);
  assert.equal(lastPageStart(120, 50), 100);
});

test("pagedOffset: one page per step, clamped to the first and last page", () => {
  assert.equal(pagedOffset(0, 1, 120, 50), 50);
  assert.equal(pagedOffset(50, 1, 120, 50), 100);
  assert.equal(pagedOffset(100, 1, 120, 50), 100); // already on the last page
  assert.equal(pagedOffset(50, -1, 120, 50), 0);
  assert.equal(pagedOffset(0, -1, 120, 50), 0);
  assert.equal(pagedOffset(0, 1, 0, 50), 0); // empty fleet
});

test("toggledIds: appends when on, removes every copy when off", () => {
  assert.deepEqual(toggledIds(["a"], "b", true), ["a", "b"]);
  assert.deepEqual(toggledIds(["a", "b"], "a", false), ["b"]);
  assert.deepEqual(toggledIds([], "a", false), []);
});

test("sameIds: order-insensitive set comparison of id lists", () => {
  assert.equal(sameIds(["a", "b"], ["b", "a"]), true);
  assert.equal(sameIds([], []), true);
  assert.equal(sameIds(["a"], ["a", "b"]), false);
  assert.equal(sameIds(["a", "c"], ["a", "b"]), false);
});

test("certificate warning: only a failing renewal or a lapsed certificate counts", () => {
  const now = Date.parse("2026-12-16T12:00:00Z");
  const soon = "2026-12-16T14:00:00Z";
  const past = "2026-12-15T12:00:00Z";
  const failing = { cert_renew_failing_since: "2026-12-16T06:00:00Z", cert_renew_error: "refused" };

  assert.equal(certWarning(null, true, now), null);
  assert.equal(certWarning({ cert_not_after: "soon" }, true, now), null);
  assert.equal(certWarning({ cert_not_after: soon }, true, now), null); // renewing on schedule

  const w = certWarning({ cert_not_after: soon, ...failing }, true, now);
  assert.equal(w?.tone, "warn");
  assert.match(w!.title, /refused/);

  assert.equal(certWarning({ cert_not_after: past }, false, now)?.tone, "danger");
  // Online with an old report: it has renewed, the next report will say so.
  assert.equal(certWarning({ cert_not_after: past }, true, now), null);
});

test("rejected update: reads only a well-formed report", () => {
  assert.equal(rejectedUpdate(null), null);
  assert.equal(rejectedUpdate({ update_rejected: "1.5.3" }), null);
  assert.deepEqual(rejectedUpdate({ update_rejected: { version: "1.5.3", reason: "x" } }), {
    version: "1.5.3",
    reason: "x",
  });
});

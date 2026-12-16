// jobsParts.ts — what a Jobs refresh loads. The poll fetches the header
// summary plus only the parts the visible sub renders; a forced refresh (after
// an action) fetches every part, as the single-page refresh did.

import assert from "node:assert/strict";
import { test } from "node:test";

import { ALL_PARTS, partsForSub, refreshParts, elapsedSecs } from "../src/lib/jobsParts.ts";
import { JOBS_BUSY_POLL_MS, JOBS_IDLE_POLL_MS, jobsBusy, jobsPollInterval } from "../src/lib/jobsParts.ts";
import { SUBROUTES } from "../src/lib/routes.ts";

test("partsForSub: each sub's own parts, never the summary", () => {
  assert.deepEqual([...partsForSub("queues")], ["failures"]);
  assert.deepEqual([...partsForSub("maintenance")], ["maint"]);
  // The backup button's busy state and job tracking read the maintenance
  // registry (backup_now's last run), so the backups sub polls it too.
  assert.deepEqual([...partsForSub("backups")], ["maint", "backups"]);
  // Features, updates and logs panels load themselves.
  assert.deepEqual([...partsForSub("system")], []);
  assert.deepEqual([...partsForSub(null)], []);
});

test("partsForSub covers every Jobs sub and only known parts", () => {
  for (const sub of SUBROUTES.jobs ?? []) {
    for (const p of partsForSub(sub as Parameters<typeof partsForSub>[0])) {
      assert.ok(ALL_PARTS.includes(p), `${sub}: ${p}`);
      assert.notEqual(p, "summary");
    }
  }
});

test("refreshParts poll: summary plus the visible sub's parts", () => {
  assert.deepEqual([...refreshParts("poll", "queues")], ["summary", "failures"]);
  assert.deepEqual([...refreshParts("poll", "maintenance")], ["summary", "maint"]);
  assert.deepEqual([...refreshParts("poll", "backups")], ["summary", "maint", "backups"]);
  assert.deepEqual([...refreshParts("poll", "system")], ["summary"]);
});

test("refreshParts full: every part, in load order, whatever the sub", () => {
  for (const sub of ["queues", "maintenance", "backups", "system", null] as const) {
    assert.deepEqual([...refreshParts("full", sub)], ["summary", "failures", "maint", "backups"]);
  }
  assert.deepEqual([...ALL_PARTS], ["summary", "failures", "maint", "backups"]);
});

test("elapsedSecs: from timestamps, never a counter", () => {
  const start = "2026-01-01T00:00:00Z";
  const t0 = Date.parse(start);
  assert.equal(elapsedSecs(start, null, t0 + 90_500), 90.5);
  assert.equal(elapsedSecs(t0, null, t0 + 1000), 1);
  // An end time wins over the clock.
  assert.equal(elapsedSecs(start, "2026-01-01T00:02:00Z", t0 + 999_999), 120);
  // Clock skew never yields a negative duration.
  assert.equal(elapsedSecs(start, null, t0 - 5000), 0);
  // Unparsable start or end → null (rendered as the dash).
  assert.equal(elapsedSecs("not a date", null, t0), null);
  assert.equal(elapsedSecs(start, "nope", t0), null);
});

// --- P10 ruling 13: idle cadence ----------------------------------------------


type S = Parameters<typeof jobsBusy>[0];
type Full = Required<S> & { queues: Record<string, Record<string, number>>; extract: { depth: number; running: number } };
const idle = (): Full => ({
  queues: { scan: { todo: 0, doing: 0, succeeded: 12, failed: 1 }, thumbs: { succeeded: 4 } },
  running: [],
  scans_running: [],
  extract: { depth: 0, running: 0 },
});

test("jobsPollInterval: 15 s idle, 4 s while anything runs or is queued", () => {
  assert.equal(JOBS_BUSY_POLL_MS, 4000);
  assert.equal(JOBS_IDLE_POLL_MS, 15000);
  assert.equal(jobsPollInterval(idle()), 15000);
  const cases: Array<(s: Full) => void> = [
    (s) => (s.queues.scan.todo = 3), // queued
    (s) => (s.queues.thumbs = { doing: 1 }), // running, any queue
    (s) => (s.queues.reports = { todo: 1 }), // a queue outside the fixed order
    (s) => (s.running = [{}]),
    (s) => (s.scans_running = [{}]),
    (s) => (s.extract.depth = 7),
    (s) => (s.extract.running = 1),
  ];
  for (const mut of cases) {
    const s = idle();
    mut(s);
    assert.equal(jobsBusy(s), true, mut.toString());
    assert.equal(jobsPollInterval(s), 4000, mut.toString());
  }
});

test("jobsPollInterval: no summary yet (first load failed) polls at the busy rate", () => {
  // Until a summary arrives we do not know the system is idle; the poller's
  // own error backoff slows a failing endpoint down.
  assert.equal(jobsPollInterval(null), 4000);
});

test("jobsBusy tolerates missing optional fields", () => {
  assert.equal(jobsBusy({ queues: {} } as unknown as S), false);
});

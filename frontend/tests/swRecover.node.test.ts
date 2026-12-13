// One recovery path for a tab stuck on an old build (P10 fix wave, C1).
// After a deploy, a tab controlled by the OLD service worker reloads into the
// old precached index.html, so a plain reload cannot fix a missing chunk while
// the new SW waits. recoverAction picks: activate a waiting SW, wait for an
// installing one, or reload. recoverFromStaleBuild runs it with injected deps.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  ACTIVATE_FALLBACK_MS,
  INSTALL_WAIT_MS,
  recoverAction,
  recoverFromStaleBuild,
  type RecoverDeps,
  type RegLike,
  type WorkerLike,
} from "../src/lib/swRecover.ts";

test("recoverAction: no registration -> reload", () => {
  assert.equal(recoverAction(undefined), "reload");
  assert.equal(recoverAction(null), "reload");
});

test("recoverAction: a waiting worker is activated (even while another installs)", () => {
  assert.equal(recoverAction({ waiting: true, installing: false }), "activate");
  assert.equal(recoverAction({ waiting: true, installing: true }), "activate");
});

test("recoverAction: only an installing worker -> wait for it", () => {
  assert.equal(recoverAction({ waiting: false, installing: true }), "wait");
});

test("recoverAction: registration with nothing new -> reload", () => {
  assert.equal(recoverAction({ waiting: false, installing: false }), "reload");
});

// --- orchestration ----------------------------------------------------------

type Timer = { fn: () => void; ms: number; done: boolean };

function fakeWorker(state: string): WorkerLike & { posted: unknown[]; fire(s: string): void } {
  const listeners: (() => void)[] = [];
  const w = {
    state,
    posted: [] as unknown[],
    postMessage(m: unknown) {
      w.posted.push(m);
    },
    addEventListener(_t: "statechange", fn: () => void) {
      listeners.push(fn);
    },
    removeEventListener(_t: "statechange", fn: () => void) {
      const i = listeners.indexOf(fn);
      if (i >= 0) listeners.splice(i, 1);
    },
    fire(s: string) {
      w.state = s;
      for (const fn of [...listeners]) fn();
    },
  };
  return w;
}

function harness(reg: RegLike | undefined) {
  const timers: Timer[] = [];
  const ccListeners: (() => void)[] = [];
  let reloads = 0;
  const deps: RecoverDeps = {
    getRegistration: async () => reg,
    onControllerChange: (fn) => {
      ccListeners.push(fn);
    },
    reload: () => {
      reloads++;
    },
    setTimeout: (fn, ms) => {
      const t = { fn, ms, done: false };
      timers.push(t);
      return () => {
        t.done = true;
      };
    },
  };
  return {
    deps,
    reloads: () => reloads,
    controllerChange: () => {
      for (const fn of [...ccListeners]) fn();
    },
    runTimers: (ms: number) => {
      for (const t of timers) if (!t.done && t.ms <= ms) {
        t.done = true;
        t.fn();
      }
    },
    timers,
  };
}

const tick = () => new Promise((r) => setImmediate(r));

test("no registration: plain reload", async () => {
  const h = harness(undefined);
  await recoverFromStaleBuild(h.deps);
  assert.equal(h.reloads(), 1);
});

test("waiting worker: SKIP_WAITING, then exactly one reload on controllerchange", async () => {
  const waiting = fakeWorker("installed");
  const h = harness({ waiting, installing: null, update: async () => {} });
  await recoverFromStaleBuild(h.deps);
  assert.deepEqual(waiting.posted, [{ type: "SKIP_WAITING" }]);
  assert.equal(h.reloads(), 0, "waits for the new SW to take control");
  h.controllerChange();
  h.controllerChange();
  h.runTimers(ACTIVATE_FALLBACK_MS);
  assert.equal(h.reloads(), 1, "controllerchange and the fallback timer reload once between them");
});

test("waiting worker that never takes control: the fallback timer reloads once", async () => {
  const waiting = fakeWorker("installed");
  const h = harness({ waiting, installing: null, update: async () => {} });
  await recoverFromStaleBuild(h.deps);
  h.runTimers(ACTIVATE_FALLBACK_MS);
  assert.equal(h.reloads(), 1);
  h.controllerChange();
  assert.equal(h.reloads(), 1);
});

test("deploy not yet noticed: update() finds it, it installs, then it is activated", async () => {
  const fresh = fakeWorker("installing");
  const reg: RegLike & { waiting: WorkerLike | null; installing: WorkerLike | null } = {
    waiting: null,
    installing: null,
    update: async () => {
      reg.installing = fresh;
    },
  };
  const h = harness(reg);
  const done = recoverFromStaleBuild(h.deps);
  await tick();
  // installed: the browser moves it to .waiting
  reg.installing = null;
  reg.waiting = fresh;
  fresh.fire("installed");
  await done;
  assert.deepEqual(fresh.posted, [{ type: "SKIP_WAITING" }]);
  h.controllerChange();
  assert.equal(h.reloads(), 1);
});

test("an install that never finishes: reload after the install wait", async () => {
  const fresh = fakeWorker("installing");
  const h = harness({ waiting: null, installing: fresh, update: async () => {} });
  const done = recoverFromStaleBuild(h.deps);
  await tick();
  h.runTimers(INSTALL_WAIT_MS);
  await done;
  assert.equal(h.reloads(), 1);
  assert.deepEqual(fresh.posted, []);
});

test("update() rejecting (offline) still recovers with what is there", async () => {
  const h = harness({ waiting: null, installing: null, update: async () => {
    throw new Error("offline");
  } });
  await recoverFromStaleBuild(h.deps);
  assert.equal(h.reloads(), 1);
});

test("getRegistration rejecting: plain reload", async () => {
  const h = harness(undefined);
  h.deps.getRegistration = async () => {
    throw new Error("insecure context");
  };
  await recoverFromStaleBuild(h.deps);
  assert.equal(h.reloads(), 1);
});

test("a second call while one is in flight does nothing (double click, guard + click)", async () => {
  const waiting = fakeWorker("installed");
  const h = harness({ waiting, installing: null, update: async () => {} });
  const deps = h.deps;
  await Promise.all([recoverFromStaleBuild(deps), recoverFromStaleBuild(deps)]);
  assert.equal(waiting.posted.length, 1);
  h.controllerChange();
  assert.equal(h.reloads(), 1);
});

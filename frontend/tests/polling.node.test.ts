// Visibility-aware poller: ticks only while the tab is visible, refreshes on
// return. Runs on Node's built-in test runner (`npm test` from frontend/);
// createPoller takes its clock and visibility as deps, so a hand-rolled fake
// timer and a boolean switch stand in for the browser.

import assert from "node:assert/strict";
import { test } from "node:test";

import { BACKOFF_AFTER, MAX_BACKOFF_MS, createPoller, effectiveInterval, jittered, nextDelay, pollResult, type PollerDeps } from "../src/lib/polling.ts";

// Fake clock + visibility: timers are stored with their delay; `tick()`
// fires every pending timer once (a fired timer is gone; the poller re-arms);
// `setVisible()` flips the switch and notifies subscribers like a
// `visibilitychange` event would. `advance(ms)` moves the injected `now()`
// clock, which only the return-refresh rate limit reads; `periods()` lists
// the delay each setTimeout call was armed with. `random` is fixed at 0.5
// (no jitter) unless a test passes its own.
function fakeDeps(random: () => number = () => 0.5) {
  const timers = new Map<number, () => void>();
  const listeners = new Set<() => void>();
  const periods: number[] = [];
  let nextId = 1;
  let visible = true;
  let clock = 0;
  const deps: PollerDeps = {
    setTimeout: ((cb: () => void, ms: number) => {
      const id = nextId++;
      timers.set(id, cb);
      periods.push(ms);
      return id;
    }) as unknown as typeof globalThis.setTimeout,
    clearTimeout: ((id: number) => {
      timers.delete(id);
    }) as unknown as typeof globalThis.clearTimeout,
    isVisible: () => visible,
    onVisibility: (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    now: () => clock,
    random,
  };
  return {
    deps,
    tick: () => {
      const due = [...timers];
      timers.clear();
      due.forEach(([, cb]) => cb());
    },
    setVisible: (v: boolean) => {
      visible = v;
      [...listeners].forEach((cb) => cb());
    },
    advance: (ms: number) => {
      clock += ms;
    },
    periods: () => periods,
    lastPeriod: () => periods[periods.length - 1],
    liveIntervals: () => timers.size,
    liveListeners: () => listeners.size,
  };
}

const settle = () => new Promise((r) => setImmediate(r));

test("ticks call fn while visible, and not on creation by default", () => {
  const f = fakeDeps();
  let calls = 0;
  createPoller(() => calls++, 1000, f.deps);
  assert.equal(calls, 0);
  f.tick();
  f.tick();
  assert.equal(calls, 2);
});

test("immediate: true calls fn once at creation", () => {
  const f = fakeDeps();
  let calls = 0;
  createPoller(() => calls++, 1000, f.deps, { immediate: true });
  assert.equal(calls, 1);
});

test("ticks are skipped while hidden", () => {
  const f = fakeDeps();
  let calls = 0;
  createPoller(() => calls++, 1000, f.deps, { refreshOnReturn: false });
  f.setVisible(false);
  f.tick();
  f.tick();
  assert.equal(calls, 0);
});

test("returning to visible refreshes once (refreshOnReturn defaults on)", () => {
  const f = fakeDeps();
  let calls = 0;
  createPoller(() => calls++, 1000, f.deps);
  f.setVisible(false);
  assert.equal(calls, 0); // going hidden never fires fn
  f.setVisible(true);
  assert.equal(calls, 1);
  f.tick();
  assert.equal(calls, 2);
});

test("refreshOnReturn: false does not refresh on return", () => {
  const f = fakeDeps();
  let calls = 0;
  createPoller(() => calls++, 1000, f.deps, { refreshOnReturn: false });
  f.setVisible(false);
  f.setVisible(true);
  assert.equal(calls, 0);
});

test("stop() clears the interval, unsubscribes, and prevents further calls", () => {
  const f = fakeDeps();
  let calls = 0;
  const p = createPoller(() => calls++, 1000, f.deps);
  assert.equal(f.liveIntervals(), 1);
  assert.equal(f.liveListeners(), 1);
  p.stop();
  assert.equal(f.liveIntervals(), 0);
  assert.equal(f.liveListeners(), 0);
  f.tick();
  f.setVisible(false);
  f.setVisible(true);
  assert.equal(calls, 0);
});

test("the timer is armed with the requested period (no jitter at random 0.5)", () => {
  const f = fakeDeps();
  createPoller(() => {}, 1234, f.deps);
  assert.deepEqual(f.periods(), [1234]);
  f.tick();
  assert.deepEqual(f.periods(), [1234, 1234]);
});

test("return-refresh within intervalMs of the last call is skipped", () => {
  const f = fakeDeps();
  let calls = 0;
  createPoller(() => calls++, 1000, f.deps);
  f.tick(); // last call at t=0
  assert.equal(calls, 1);
  f.advance(400);
  f.setVisible(false);
  f.setVisible(true); // 400ms since the tick: too soon
  assert.equal(calls, 1);
  f.tick(); // ticks are not rate-limited
  assert.equal(calls, 2);
});

test("return-refresh after intervalMs since the last call fires", () => {
  const f = fakeDeps();
  let calls = 0;
  createPoller(() => calls++, 1000, f.deps, { immediate: true }); // t=0
  f.advance(1000);
  f.setVisible(false);
  f.setVisible(true);
  assert.equal(calls, 2);
  // ...and that return-refresh itself counts as the last call.
  f.advance(10);
  f.setVisible(false);
  f.setVisible(true);
  assert.equal(calls, 2);
});

test("an fn returning a pending promise is not called again until it settles", async () => {
  const f = fakeDeps();
  let calls = 0;
  let settle: () => void = () => {};
  createPoller(
    () => {
      calls++;
      return new Promise<void>((r) => {
        settle = r;
      });
    },
    1000,
    f.deps,
    { immediate: true },
  );
  assert.equal(calls, 1);
  f.tick();
  f.advance(5000);
  f.setVisible(false);
  f.setVisible(true); // return-refresh is skipped too
  assert.equal(calls, 1);
  settle();
  await new Promise((r) => setImmediate(r)); // let the in-flight flag clear
  f.tick();
  assert.equal(calls, 2);
});

test("a rejected in-flight promise clears the guard", async () => {
  const f = fakeDeps();
  let calls = 0;
  let fail: () => void = () => {};
  createPoller(
    () => {
      calls++;
      return new Promise<void>((_, rej) => {
        fail = () => rej(new Error("x"));
      });
    },
    1000,
    f.deps,
    { immediate: true },
  );
  fail();
  await new Promise((r) => setImmediate(r));
  f.tick();
  assert.equal(calls, 2);
});

test("stop() works while a call is in flight", () => {
  const f = fakeDeps();
  let calls = 0;
  const p = createPoller(
    () => {
      calls++;
      return new Promise<void>(() => {});
    },
    1000,
    f.deps,
    { immediate: true },
  );
  p.stop();
  assert.equal(f.liveIntervals(), 0);
  assert.equal(f.liveListeners(), 0);
  f.tick();
  assert.equal(calls, 1);
});

// --- P10 ruling 13: jitter and error backoff ---------------------------------

test("jittered: ±10% across the whole random range, centred at 0.5", () => {
  assert.equal(jittered(1000, 0), 900);
  assert.equal(jittered(1000, 0.5), 1000);
  assert.equal(jittered(1000, 0.999999) <= 1100, true);
  for (let i = 0; i < 1000; i++) {
    const d = jittered(4000, Math.random());
    assert.ok(d >= 3600 && d <= 4400, String(d));
  }
});

test("effectiveInterval: base until BACKOFF_AFTER failures, then doubles, capped", () => {
  assert.equal(BACKOFF_AFTER, 2);
  assert.equal(MAX_BACKOFF_MS, 60_000);
  assert.equal(effectiveInterval(4000, 0), 4000);
  assert.equal(effectiveInterval(4000, 1), 4000);
  assert.equal(effectiveInterval(4000, 2), 8000);
  assert.equal(effectiveInterval(4000, 3), 16000);
  assert.equal(effectiveInterval(4000, 4), 32000);
  assert.equal(effectiveInterval(4000, 5), 60000);
  assert.equal(effectiveInterval(4000, 50), 60000); // no overflow to Infinity/NaN
  // A base above the cap is never shortened by backing off.
  assert.equal(effectiveInterval(90_000, 5), 90_000);
});

test("each armed delay is jittered within ±10% by the injected random", () => {
  const seq = [0, 1 - 1e-9, 0.25];
  let i = 0;
  const f = fakeDeps(() => seq[i++ % seq.length]);
  createPoller(() => {}, 1000, f.deps);
  f.tick();
  f.tick();
  const [a, b, c] = f.periods();
  assert.equal(a, 900);
  assert.ok(b > 1099 && b <= 1100);
  assert.equal(c, 950);
});

test("backoff: failures grow the delay after the second, success resets it", async () => {
  const f = fakeDeps();
  let fail = true;
  createPoller(() => (fail ? Promise.reject(new Error("down")) : Promise.resolve()), 4000, f.deps);
  assert.equal(f.lastPeriod(), 4000);
  // At the cap the jitter only goes down: 60 s × (1 − 0.1 × 0.5).
  const expect = [4000, 8000, 16000, 32000, 57000, 57000];
  for (const want of expect) {
    f.tick();
    await settle();
    assert.equal(f.lastPeriod(), want);
  }
  fail = false;
  f.tick();
  await settle();
  assert.equal(f.lastPeriod(), 4000);
});

test("backoff: a synchronous throw counts as a failure and still re-arms", () => {
  const f = fakeDeps();
  createPoller(() => {
    throw new Error("boom");
  }, 1000, f.deps);
  assert.throws(() => f.tick(), /boom/);
  assert.equal(f.liveIntervals(), 1);
  assert.equal(f.lastPeriod(), 1000);
  assert.throws(() => f.tick(), /boom/);
  assert.equal(f.lastPeriod(), 2000);
});

test("backoff: at the cap the jitter is downward only, so retries stay spread", async () => {
  for (const r of [0, 0.25, 0.5, 1 - 1e-9]) {
    const f = fakeDeps(() => r);
    createPoller(() => Promise.reject(new Error("x")), 4000, f.deps);
    for (let n = 0; n < 8; n++) {
      f.tick();
      await settle();
    }
    assert.equal(f.lastPeriod(), MAX_BACKOFF_MS * (1 - 0.1 * r), String(r));
  }
});

test("nextDelay: ±jitter below the cap, downward-only at it, never above it", () => {
  assert.equal(nextDelay(4000, 0, 0), 3600);
  assert.equal(nextDelay(4000, 0, 0.999), 4000 * (1 + 0.1 * (2 * 0.999 - 1)));
  // 7 s × 8 = 56 s: below the cap, but +10% would pass it → clamped.
  assert.equal(nextDelay(7000, 4, 1 - 1e-9), 60_000);
  assert.equal(nextDelay(7000, 4, 0), 56_000 * 0.9);
  assert.equal(nextDelay(4000, 5, 0), 60_000);
  assert.equal(nextDelay(4000, 5, 0.5), 57_000);
  for (let i = 0; i < 500; i++) {
    const d = nextDelay(4000, 9, Math.random());
    assert.ok(d > 54_000 && d <= 60_000, String(d));
  }
  // Base above the cap: its own value is the ceiling.
  assert.equal(nextDelay(90_000, 5, 0), 90_000);
});

test("an fn returning undefined is a skipped tick: it neither fails nor resets", async () => {
  const f = fakeDeps();
  let mode: "fail" | "skip" = "fail";
  createPoller(() => (mode === "fail" ? Promise.reject(new Error("x")) : undefined), 1000, f.deps);
  for (let n = 0; n < 3; n++) {
    f.tick();
    await settle();
  }
  assert.equal(f.lastPeriod(), 4000);
  mode = "skip";
  f.tick();
  await settle();
  assert.equal(f.lastPeriod(), 4000); // still backed off
});

test("pollResult: rejects when the load reports a failure, resolves otherwise", async () => {
  let err = "";
  await pollResult(Promise.resolve(), () => err);
  err = "Network down";
  await assert.rejects(pollResult(Promise.resolve(), () => err), /Network down/);
  // Read after the load settles, not before.
  let late = "";
  const p = pollResult(
    new Promise<void>((r) =>
      setImmediate(() => {
        late = "boom";
        r();
      }),
    ),
    () => late,
  );
  await assert.rejects(p, /boom/);
  // A truthy non-string flag still fails, with a generic message.
  await assert.rejects(pollResult(Promise.resolve(), () => true), /poll failed/);
  // The load's own rejection passes through.
  await assert.rejects(pollResult(Promise.reject(new Error("own")), () => ""), /own/);
});

test("a site wrapped with pollResult backs off while its load reports errors", async () => {
  const f = fakeDeps();
  let error = "";
  const load = async () => {
    error = "down";
  };
  createPoller(() => pollResult(load(), () => error), 1000, f.deps);
  for (let n = 0; n < 3; n++) {
    f.tick();
    await settle();
  }
  assert.equal(f.lastPeriod(), 4000);
});

test("backoff: a successful return-refresh resets the count too", async () => {
  const f = fakeDeps();
  let fail = true;
  createPoller(() => (fail ? Promise.reject(new Error("x")) : Promise.resolve()), 1000, f.deps);
  for (let n = 0; n < 3; n++) {
    f.tick();
    await settle();
  }
  assert.equal(f.lastPeriod(), 4000);
  fail = false;
  f.advance(10_000);
  f.setVisible(false);
  f.setVisible(true);
  await settle();
  f.tick(); // the timer armed under backoff fires; the next one is base again
  await settle();
  assert.equal(f.lastPeriod(), 1000);
});

test("the next timer is armed only once the call settles (no overlap)", async () => {
  const f = fakeDeps();
  let done: () => void = () => {};
  createPoller(() => new Promise<void>((r) => (done = r)), 1000, f.deps);
  f.tick();
  assert.equal(f.liveIntervals(), 0); // waiting on the call, nothing armed
  done();
  await settle();
  assert.equal(f.liveIntervals(), 1);
});

test("hidden: ticks still skip and keep re-arming at the base delay", () => {
  const f = fakeDeps();
  let calls = 0;
  createPoller(() => calls++, 1000, f.deps, { refreshOnReturn: false });
  f.setVisible(false);
  f.tick();
  f.tick();
  assert.equal(calls, 0);
  assert.equal(f.liveIntervals(), 1);
  assert.deepEqual(f.periods(), [1000, 1000, 1000]);
});

test("a tick while a return-refresh call is in flight skips and re-arms", async () => {
  const f = fakeDeps();
  let calls = 0;
  let done: () => void = () => {};
  createPoller(
    () => {
      calls++;
      return new Promise<void>((r) => (done = r));
    },
    1000,
    f.deps,
    { immediate: true },
  );
  f.tick(); // in flight from `immediate`: skipped
  assert.equal(calls, 1);
  assert.equal(f.liveIntervals(), 1);
  done();
  await settle();
  f.tick();
  assert.equal(calls, 2);
});

test("fixedCadence: no jitter and no backoff (local clocks)", async () => {
  const f = fakeDeps(() => 0);
  createPoller(() => Promise.reject(new Error("x")), 1000, f.deps, { fixedCadence: true });
  for (let n = 0; n < 4; n++) {
    f.tick();
    await settle();
  }
  assert.deepEqual(f.periods(), [1000, 1000, 1000, 1000, 1000]);
});

test("a function interval is read fresh at every arm (cadence switch)", async () => {
  const f = fakeDeps();
  let ms = 4000;
  createPoller(() => {}, () => ms, f.deps);
  assert.equal(f.lastPeriod(), 4000);
  ms = 15000;
  f.tick();
  assert.equal(f.lastPeriod(), 15000);
});

test("stop() during an in-flight call: settling does not re-arm", async () => {
  const f = fakeDeps();
  let done: () => void = () => {};
  const p = createPoller(() => new Promise<void>((r) => (done = r)), 1000, f.deps);
  f.tick();
  p.stop();
  done();
  await settle();
  assert.equal(f.liveIntervals(), 0);
});

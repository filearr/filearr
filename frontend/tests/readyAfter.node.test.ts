// Search's first paint waits on its vocabularies, but never longer than a
// cap (P10 ruling 15): readyAfter(p, ms) resolves at the earlier of `p`
// settling (fulfilled OR rejected) and `ms` elapsing. A hand-rolled timer
// stands in for setTimeout/clearTimeout.

import assert from "node:assert/strict";
import { test } from "node:test";

import { readyAfter, type ReadyTimer } from "../src/lib/readyAfter.ts";

function fakeTimer() {
  const timers = new Map<number, { cb: () => void; ms: number }>();
  let id = 0;
  const timer: ReadyTimer = {
    set: (cb, ms) => {
      timers.set(++id, { cb, ms });
      return id;
    },
    clear: (h) => void timers.delete(h as number),
  };
  const fire = () => {
    for (const [k, t] of [...timers]) {
      timers.delete(k);
      t.cb();
    }
  };
  return { timer, timers, fire };
}

const flush = () => new Promise<void>((r) => setImmediate(r));

test("resolves when the promise settles first, and clears its timer", async () => {
  const { timer, timers } = fakeTimer();
  let done = false;
  const out = readyAfter(Promise.resolve("x"), 1000, timer).then(() => (done = true));
  assert.equal([...timers.values()][0]?.ms, 1000);
  await out;
  assert.equal(done, true);
  assert.equal(timers.size, 0, "timer cleared once the promise won");
});

test("a rejected promise also releases (settled, not fulfilled)", async () => {
  const { timer, timers } = fakeTimer();
  await readyAfter(Promise.reject(new Error("offline")), 1000, timer);
  assert.equal(timers.size, 0);
});

test("resolves at the cap when the promise is still pending", async () => {
  const { timer, fire } = fakeTimer();
  let done = false;
  void readyAfter(new Promise<never>(() => {}), 1000, timer).then(() => (done = true));
  await flush();
  assert.equal(done, false, "still waiting before the cap");
  fire();
  await flush();
  assert.equal(done, true, "released by the cap");
});

test("a late settle after the cap is harmless", async () => {
  const { timer, fire } = fakeTimer();
  let release!: () => void;
  const slow = new Promise<void>((r) => (release = r));
  let calls = 0;
  void readyAfter(slow, 1000, timer).then(() => calls++);
  fire();
  await flush();
  release();
  await flush();
  assert.equal(calls, 1);
});

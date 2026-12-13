// thumbQueue.ts — the thumbnail concurrency cap (P10 ruling 14). A pure FIFO
// scheduler: at most `max` grants outstanding; a release (load, error, abort
// or a removed tile) hands the slot to the oldest waiter; a waiter that goes
// away before its turn is dropped from the queue.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  THUMB_CONCURRENCY,
  THUMB_DRAIN_MS,
  createThumbQueue,
  createThumbSlot,
  thumbQueue,
  type ThumbGrant,
} from "../src/lib/thumbQueue.ts";

test("the module queue caps at 4", () => {
  assert.equal(THUMB_CONCURRENCY, 4);
  assert.equal(thumbQueue.max, 4);
});

test("grants at once while under the cap, then queues", () => {
  const q = createThumbQueue(2);
  const got: string[] = [];
  q.request(() => got.push("a"));
  q.request(() => got.push("b"));
  q.request(() => got.push("c"));
  assert.deepEqual(got, ["a", "b"]);
  assert.equal(q.active(), 2);
  assert.equal(q.waiting(), 1);
});

test("a release hands the slot to the oldest waiter (FIFO)", () => {
  const q = createThumbQueue(1);
  const got: string[] = [];
  const a = q.request(() => got.push("a"));
  const b = q.request(() => got.push("b"));
  q.request(() => got.push("c"));
  q.request(() => got.push("d"));
  a.release();
  assert.deepEqual(got, ["a", "b"]);
  b.release();
  assert.deepEqual(got, ["a", "b", "c"]);
  assert.equal(q.active(), 1);
  assert.equal(q.waiting(), 1);
});

test("never more than max in flight across any request/release order", () => {
  const q = createThumbQueue(4);
  const live = new Set<number>();
  let peak = 0;
  const tickets: { release(): void }[] = [];
  let seed = 7;
  const rnd = () => ((seed = (seed * 1103515245 + 12345) % 2 ** 31) / 2 ** 31);
  for (let i = 0; i < 500; i++) {
    if (rnd() < 0.6 || tickets.length === 0) {
      const n = i;
      tickets.push(
        q.request(() => {
          live.add(n);
          peak = Math.max(peak, live.size);
        }),
      );
      // Remember which number this ticket is for removal.
      (tickets[tickets.length - 1] as { n?: number }).n = n;
    } else {
      const t = tickets.splice(Math.floor(rnd() * tickets.length), 1)[0] as { release(): void; n?: number };
      live.delete(t.n!);
      t.release();
    }
    assert.ok(q.active() <= 4);
    assert.equal(q.active(), live.size);
  }
  assert.equal(peak, 4);
});

test("a waiter released before its turn is removed and never granted", () => {
  const q = createThumbQueue(1);
  const got: string[] = [];
  const a = q.request(() => got.push("a"));
  const b = q.request(() => got.push("b"));
  q.request(() => got.push("c"));
  b.release(); // tile destroyed while queued
  assert.equal(q.waiting(), 1);
  assert.equal(q.active(), 1); // b held no slot
  a.release();
  assert.deepEqual(got, ["a", "c"]);
});

test("release is idempotent: a double release frees one slot only", () => {
  const q = createThumbQueue(1);
  const got: string[] = [];
  const a = q.request(() => got.push("a"));
  q.request(() => got.push("b"));
  q.request(() => got.push("c"));
  a.release();
  a.release(); // load then destroy: must not free b's slot
  assert.deepEqual(got, ["a", "b"]);
  assert.equal(q.active(), 1);
  assert.equal(q.waiting(), 1);
});

test("a grant callback that releases at once (cached image) keeps the queue moving", () => {
  const q = createThumbQueue(1);
  const got: string[] = [];
  const hold = q.request(() => got.push("hold"));
  const tickets: { release(): void }[] = [];
  for (const k of ["a", "b", "c"]) {
    const t = q.request(() => {
      got.push(k);
      t.release();
    });
    tickets.push(t);
  }
  hold.release();
  assert.deepEqual(got, ["hold", "a", "b", "c"]);
  assert.equal(q.active(), 0);
  assert.equal(q.waiting(), 0);
});

test("a throwing grant callback does not leak or stall the queue", () => {
  const q = createThumbQueue(1);
  const got: string[] = [];
  const hold = q.request(() => {});
  q.request(() => {
    throw new Error("x");
  });
  q.request(() => got.push("c"));
  assert.throws(() => hold.release(), /x/);
  // The throwing waiter's slot is given back; c is next.
  assert.deepEqual(got, ["c"]);
  assert.equal(q.active(), 1);
});

test("ticket.granted() reflects the ticket's state", () => {
  const q = createThumbQueue(1);
  const a = q.request(() => {});
  const b = q.request(() => {});
  assert.equal(a.granted(), true);
  assert.equal(b.granted(), false);
  a.release();
  assert.equal(a.granted(), false);
  assert.equal(b.granted(), true);
});

// --- createThumbSlot: one Thumb's binding to the queue ------------------------

function slotRig(max = 1) {
  const q = createThumbQueue(max);
  const grants: ThumbGrant[] = [];
  const timers: { fn: () => void; ms: number; done: boolean }[] = [];
  const slot = createThumbSlot(q, (g) => grants.push(g), {
    setTimeout: (fn, ms) => {
      const t = { fn, ms, done: false };
      timers.push(t);
      return () => {
        t.done = true;
      };
    },
  });
  const runTimers = () => {
    for (const t of timers) if (!t.done) {
      t.done = true;
      t.fn();
    }
  };
  const last = () => grants[grants.length - 1];
  return { q, slot, grants, granted: () => grants.map((g) => g.url), last, timers, runTimers };
}

test("slot: requests only while near, and is granted for its url", () => {
  const { q, slot, granted } = slotRig();
  slot.want("A");
  assert.equal(q.active() + q.waiting(), 0); // not near yet: nothing asked
  slot.setNear(true);
  assert.deepEqual(granted(), ["A"]);
  assert.equal(q.active(), 1);
});

test("slot: a load/error settles only its own grant (a stale event is ignored)", () => {
  const { q, slot, granted, grants } = slotRig(2);
  slot.setNear(true);
  slot.want("A");
  slot.want("B"); // the URL changed: A's ticket is released, B is granted
  assert.deepEqual(granted(), ["A", "B"]);
  assert.equal(q.active(), 1);
  assert.equal(slot.settle(grants[0]), false); // late event of the replaced image
  assert.equal(q.active(), 1); // B still holds its slot
  assert.equal(slot.settle(grants[1]), true);
  assert.equal(q.active(), 0);
});

test("slot: A → B → A, a late event of the FIRST A never frees the new A's slot", () => {
  const { q, slot, grants } = slotRig(4);
  slot.setNear(true);
  slot.want("A");
  const a1 = grants[0];
  slot.started(a1);
  slot.want("B");
  slot.stopped(a1); // the first A's <img> was torn down (src cleared)
  slot.want("A");
  const a2 = grants[grants.length - 1];
  assert.equal(a2.url, "A");
  assert.notEqual(a2, a1);
  assert.equal(q.active(), 1);
  assert.equal(slot.settle(a1), false); // the old A's late load event
  assert.equal(q.active(), 1, "the new A still holds its slot");
  assert.equal(slot.settle(a2), true);
  assert.equal(q.active(), 0);
});

test("slot: A → B → A asks the queue again (no cap bypass)", () => {
  const { q, slot, granted } = slotRig(1);
  const other = q.request(() => {}); // the only slot is busy
  slot.setNear(true);
  slot.want("A");
  slot.want("B");
  slot.want("A");
  assert.deepEqual(granted(), []); // A never reuses an old grant
  assert.equal(q.waiting(), 1);
  other.release();
  assert.deepEqual(granted(), ["A"]);
});

test("slot: a waiting ticket is dropped when the tile leaves the margin, re-asked on return", () => {
  const { q, slot, granted } = slotRig(1);
  const other = q.request(() => {});
  slot.setNear(true);
  slot.want("A");
  assert.equal(q.waiting(), 1);
  slot.setNear(false); // scrolled past while queued
  assert.equal(q.waiting(), 0);
  // A later tile queued meanwhile is served first.
  const later: string[] = [];
  q.request(() => later.push("C"));
  other.release();
  assert.deepEqual(later, ["C"]);
  slot.setNear(true); // back in view: queues again, at the end
  assert.equal(q.waiting(), 1);
  assert.deepEqual(granted(), []);
});

test("slot: a granted ticket is kept when the tile leaves the margin", () => {
  const { q, slot, granted } = slotRig(1);
  slot.setNear(true);
  slot.want("A");
  slot.setNear(false);
  assert.deepEqual(granted(), ["A"]);
  assert.equal(q.active(), 1); // the load is under way; it finishes
});

test("slot: once settled, near flips never ask again for the same url", () => {
  const { q, slot, granted, last } = slotRig(1);
  slot.setNear(true);
  slot.want("A");
  slot.settle(last());
  slot.setNear(false);
  slot.setNear(true);
  assert.deepEqual(granted(), ["A"]);
  assert.equal(q.active() + q.waiting(), 0);
  // A new url (the video retry) asks again.
  slot.want("A?retry=1");
  assert.deepEqual(granted(), ["A", "A?retry=1"]);
});

test("slot: want(null) releases at once when no image started (waiting or granted)", () => {
  const { q, slot } = slotRig(1);
  slot.setNear(true);
  slot.want("A");
  assert.equal(q.active(), 1);
  slot.want(null);
  assert.equal(q.active(), 0);
  const hold = q.request(() => {});
  slot.want("B");
  assert.equal(q.waiting(), 1);
  slot.want(null);
  assert.equal(q.waiting(), 0);
  hold.release();
});

test("slot: a grant for a url that is no longer wanted is never delivered", () => {
  const { q, slot, granted } = slotRig(1);
  const hold = q.request(() => {});
  slot.setNear(true);
  slot.want("A");
  slot.want("B");
  hold.release();
  assert.deepEqual(granted(), ["B"]);
  assert.equal(q.active(), 1);
});

// --- drain: an abandoned image keeps its slot until its request is stopped --

test("drain: a removed tile whose image started holds its slot until the <img> is stopped", () => {
  const { q, slot, last } = slotRig(1);
  slot.setNear(true);
  slot.want("A");
  const a = last();
  slot.started(a);
  slot.want(null); // the tile is removed (list → grid)
  assert.equal(q.active(), 1, "still draining: its request may be on the wire");
  const next: string[] = [];
  q.request(() => next.push("grid tile"));
  assert.deepEqual(next, [], "the freed-looking slot is not handed on yet");
  slot.stopped(a); // the <img> teardown cleared its src (request cancelled)
  assert.deepEqual(next, ["grid tile"]);
});

test("drain: a load/error of the abandoned image also ends the drain", () => {
  const { q, slot, last } = slotRig(1);
  slot.setNear(true);
  slot.want("A");
  const a = last();
  slot.started(a);
  slot.want("B");
  assert.equal(q.active(), 1);
  assert.equal(q.waiting(), 1); // B waits behind A's drain
  assert.equal(slot.settle(a), false);
  assert.equal(q.active(), 1); // B now holds it
  assert.equal(q.waiting(), 0);
});

test("drain: capped by a timer for a browser that never reports", () => {
  const { q, slot, last, timers, runTimers } = slotRig(1);
  slot.setNear(true);
  slot.want("A");
  slot.started(last());
  slot.want(null);
  assert.equal(q.active(), 1);
  assert.equal(timers.length, 1);
  assert.equal(timers[0].ms, THUMB_DRAIN_MS);
  runTimers();
  assert.equal(q.active(), 0);
});

test("drain: an <img> stopped before the slot lets go frees at once (teardown order)", () => {
  const { q, slot, last, timers } = slotRig(1);
  slot.setNear(true);
  slot.want("A");
  const a = last();
  slot.started(a);
  slot.stopped(a); // the <img> teardown ran first
  slot.want(null);
  assert.equal(q.active(), 0);
  assert.equal(timers.filter((t) => !t.done).length, 0);
});

test("drain: never more than max in flight across a list → grid swap", () => {
  const q = createThumbQueue(4);
  let inFlight = 0;
  let peak = 0;
  const rows = Array.from({ length: 4 }, (_, i) => {
    const s = createThumbSlot(q, (g) => {
      s.started(g);
      inFlight++;
      peak = Math.max(peak, inFlight);
    }, { setTimeout: () => () => {} });
    s.setNear(true);
    s.want(`row${i}`);
    return s;
  });
  // The rows go away; their images keep downloading until stopped.
  for (const s of rows) s.want(null);
  const tiles = Array.from({ length: 8 }, (_, i) => {
    const s = createThumbSlot(q, (g) => {
      s.started(g);
      inFlight++;
      peak = Math.max(peak, inFlight);
    });
    s.setNear(true);
    s.want(`tile${i}`);
    return s;
  });
  assert.equal(peak, 4, "no tile starts while the rows still download");
  assert.equal(tiles.length, 8);
  assert.equal(q.waiting(), 8);
});

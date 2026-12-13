// vite:preloadError recovery (P10 ruling 6): a missing chunk (a deploy replaced
// the hashed file this tab still references) earns ONE automatic reload; a
// second failure within 60 s means the reload did not help, so the page's
// "reload Filearr" block shows instead of a reload loop. DOM-free; storage,
// clock and reload are injected.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  PRELOAD_LOOP_WINDOW_MS,
  PRELOAD_RELOAD_KEY,
  handlePreloadError,
  shouldReload,
  windowNameChannel,
  type MarkChannel,
} from "../src/lib/preloadGuard.ts";

// A channel whose value survives a reload (persistent: true) or does not
// (safeStorage's in-memory fallback when localStorage is blocked).
function fakeChannel(initial: string | null = null, persistent = true) {
  const box = { value: initial };
  const channel: MarkChannel = {
    read: () => box.value,
    write: (v) => {
      box.value = v;
      return persistent;
    },
  };
  return { channel, box, reloadSurvivor: () => (persistent ? box.value : null) };
}

test("window is 60 s", () => {
  assert.equal(PRELOAD_LOOP_WINDOW_MS, 60_000);
});

test("shouldReload: no mark -> reload", () => {
  assert.equal(shouldReload(null, 1_000_000), true);
});

test("shouldReload: a mark inside the window -> no reload", () => {
  const now = 1_000_000;
  assert.equal(shouldReload(String(now), now), false);
  assert.equal(shouldReload(String(now - 59_999), now), false);
});

test("shouldReload: a mark at or past the window -> reload again", () => {
  const now = 1_000_000;
  assert.equal(shouldReload(String(now - 60_000), now), true);
  assert.equal(shouldReload(String(now - 3_600_000), now), true);
});

test("shouldReload: a garbled or future mark does not block recovery", () => {
  const now = 1_000_000;
  for (const bad of ["", "abc", "NaN", "-5x", String(now + 5_000)]) {
    assert.equal(shouldReload(bad, now), true, bad);
  }
});

test("handlePreloadError: first failure marks and reloads exactly once", () => {
  const { channel, box } = fakeChannel();
  let reloads = 0;
  const r = handlePreloadError({ channels: [channel], now: () => 5_000_000, reload: () => void reloads++ });
  assert.equal(r, true);
  assert.equal(reloads, 1);
  assert.equal(box.value, "5000000");
});

test("handlePreloadError: a second failure within 60 s does not reload and keeps the mark", () => {
  const { channel, box } = fakeChannel("5000000");
  let reloads = 0;
  const r = handlePreloadError({ channels: [channel], now: () => 5_030_000, reload: () => void reloads++ });
  assert.equal(r, false);
  assert.equal(reloads, 0);
  assert.equal(box.value, "5000000");
});

test("handlePreloadError: a failure after the window (a later deploy) reloads again", () => {
  const { channel, box } = fakeChannel("5000000");
  let reloads = 0;
  const r = handlePreloadError({ channels: [channel], now: () => 5_060_001, reload: () => void reloads++ });
  assert.equal(r, true);
  assert.equal(reloads, 1);
  assert.equal(box.value, "5060001");
});

test("handlePreloadError: any channel's recent mark blocks the reload", () => {
  const a = fakeChannel(null);
  const b = fakeChannel("5000000");
  let reloads = 0;
  handlePreloadError({ channels: [a.channel, b.channel], now: () => 5_010_000, reload: () => void reloads++ });
  assert.equal(reloads, 0);
});

test("handlePreloadError: blocked storage and no other channel -> never reloads (no loop)", () => {
  const storage = fakeChannel(null, false);
  let reloads = 0;
  // Every page load starts from what survived the last reload: nothing.
  for (let load = 0; load < 5; load++) {
    const ch = fakeChannel(storage.reloadSurvivor(), false);
    handlePreloadError({ channels: [ch.channel], now: () => 5_000_000 + load * 1000, reload: () => void reloads++ });
  }
  assert.equal(reloads, 0);
});

test("handlePreloadError: blocked storage + window.name backstop -> exactly one reload across loads", () => {
  const win = { name: "" };
  let reloads = 0;
  for (let load = 0; load < 5; load++) {
    // localStorage blocked: safeStorage's memory fallback starts empty on each load.
    const storage = fakeChannel(null, false);
    handlePreloadError({
      channels: [storage.channel, windowNameChannel(win)],
      now: () => 5_000_000 + load * 1000,
      reload: () => void reloads++,
    });
  }
  assert.equal(reloads, 1);
});

test("handlePreloadError: a channel that throws on write counts as not persisted", () => {
  const throwing: MarkChannel = {
    read: () => null,
    write: () => {
      throw new Error("nope");
    },
  };
  let reloads = 0;
  assert.equal(handlePreloadError({ channels: [throwing], now: () => 1, reload: () => void reloads++ }), false);
  assert.equal(reloads, 0);
});

test("windowNameChannel: round-trips its own mark, never clobbers a foreign window.name", () => {
  const win = { name: "" };
  const ch = windowNameChannel(win);
  assert.equal(ch.read(), null);
  assert.equal(ch.write("123"), true);
  assert.equal(ch.read(), "123");
  assert.equal(ch.write("456"), true);
  assert.equal(ch.read(), "456");
  const foreign = { name: "someone-else" };
  const fc = windowNameChannel(foreign);
  assert.equal(fc.read(), null);
  assert.equal(fc.write("1"), false);
  assert.equal(foreign.name, "someone-else");
});

test("handlePreloadError: the key is the documented one", () => {
  assert.equal(PRELOAD_RELOAD_KEY, "preloadReloadAt");
});

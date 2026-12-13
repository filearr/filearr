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
} from "../src/lib/preloadGuard.ts";

function fakeStore(initial: Record<string, string> = {}) {
  const m = new Map(Object.entries(initial));
  return {
    get: (k: string) => (m.has(k) ? m.get(k)! : null),
    set: (k: string, v: string) => void m.set(k, v),
    map: m,
  };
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
  const store = fakeStore();
  let reloads = 0;
  const r = handlePreloadError({ store, now: () => 5_000_000, reload: () => void reloads++ });
  assert.equal(r, true);
  assert.equal(reloads, 1);
  assert.equal(store.map.get(PRELOAD_RELOAD_KEY), "5000000");
});

test("handlePreloadError: a second failure within 60 s does not reload and keeps the mark", () => {
  const store = fakeStore({ [PRELOAD_RELOAD_KEY]: "5000000" });
  let reloads = 0;
  const r = handlePreloadError({ store, now: () => 5_030_000, reload: () => void reloads++ });
  assert.equal(r, false);
  assert.equal(reloads, 0);
  assert.equal(store.map.get(PRELOAD_RELOAD_KEY), "5000000");
});

test("handlePreloadError: a failure after the window (a later deploy) reloads again", () => {
  const store = fakeStore({ [PRELOAD_RELOAD_KEY]: "5000000" });
  let reloads = 0;
  const r = handlePreloadError({ store, now: () => 5_060_001, reload: () => void reloads++ });
  assert.equal(r, true);
  assert.equal(reloads, 1);
  assert.equal(store.map.get(PRELOAD_RELOAD_KEY), "5060001");
});

test("handlePreloadError: the key is the documented one", () => {
  assert.equal(PRELOAD_RELOAD_KEY, "preloadReloadAt");
});

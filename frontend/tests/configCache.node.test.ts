// configCache.ts (P9 ruling 6): the library list Admin → Custom fields reads,
// and the preset catalogue LibrariesPage hands LibraryEditModal. Both are
// shared per page load and dropped by their invalidate*() after a write.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  cachedLibraries,
  cachedPresets,
  invalidateLibraries,
  invalidatePresets,
} from "../src/lib/configCache.ts";

/** Swap in a fetch that answers `body(n)` for the n-th call and records URLs. */
async function withFetch(body: (n: number) => unknown, run: (urls: string[]) => Promise<void>) {
  const realFetch = globalThis.fetch;
  const urls: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    urls.push(String(input));
    return new Response(JSON.stringify(body(urls.length)), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  }) as typeof fetch;
  try {
    await run(urls);
  } finally {
    globalThis.fetch = realFetch;
  }
}

test("cachedLibraries: one GET /libraries per page load; invalidateLibraries refetches", async () => {
  await withFetch(
    (n) => [{ id: `l${n}`, name: `Lib ${n}` }],
    async (urls) => {
      invalidateLibraries(); // start from a clean cache
      const [a, b] = await Promise.all([cachedLibraries(), cachedLibraries()]);
      assert.equal(a, b);
      assert.equal(urls.length, 1);
      invalidateLibraries();
      const fresh = await cachedLibraries();
      assert.equal(urls.length, 2);
      assert.ok(urls.every((u) => u.endsWith("/libraries")));
      assert.deepEqual(fresh.map((l) => l.id), ["l2"]);
    },
  );
});

test("cachedPresets: one GET /presets per page load; invalidatePresets refetches", async () => {
  await withFetch(
    (n) => ({ presets: [{ name: `p${n}` }] }),
    async (urls) => {
      invalidatePresets();
      const first = await cachedPresets();
      assert.equal(await cachedPresets(), first);
      assert.equal(urls.length, 1);
      invalidatePresets();
      const fresh = await cachedPresets();
      assert.equal(urls.length, 2);
      assert.ok(urls.every((u) => u.endsWith("/presets")));
      assert.deepEqual(fresh.presets.map((p) => p.name), ["p2"]);
    },
  );
});

test("cachedLibraries and cachedPresets are independent caches", async () => {
  await withFetch(
    (n) => (n === 1 ? [] : { presets: [] }),
    async (urls) => {
      invalidateLibraries();
      invalidatePresets();
      await cachedLibraries();
      await cachedPresets();
      invalidatePresets(); // must not drop the library list
      await cachedLibraries();
      assert.equal(urls.length, 2);
    },
  );
});

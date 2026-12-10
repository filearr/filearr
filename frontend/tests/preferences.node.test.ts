// Account preferences payload + debounced saver used by the header controls.
import assert from "node:assert/strict";
import { test } from "node:test";

import { debounced, mergePreferences } from "../src/lib/preferences.ts";

test("mergePreferences keeps unrelated keys and overlays only what changed", () => {
  const existing = { theme: { mode: "light", accent: "#111111" }, share_format: "unc", other: { x: 1 } };
  assert.deepEqual(mergePreferences(existing, { theme: { mode: "dark", accent: "#111111" } }), {
    theme: { mode: "dark", accent: "#111111" },
    share_format: "unc",
    other: { x: 1 },
  });
  assert.deepEqual(mergePreferences(existing, { share_format: "url" }).theme, { mode: "light", accent: "#111111" });
  assert.deepEqual(mergePreferences(null, { share_format: "url" }), { share_format: "url" });
  assert.deepEqual(existing.share_format, "unc");
});

test("debounced collapses bursts to one trailing call with the last args; cancel drops it", async () => {
  const calls: number[] = [];
  const d = debounced((n: number) => void calls.push(n), 20);
  d(1); d(2); d(3);
  await new Promise((r) => setTimeout(r, 60));
  assert.deepEqual(calls, [3]);
  d(4);
  d.cancel();
  await new Promise((r) => setTimeout(r, 40));
  assert.deepEqual(calls, [3]);
});

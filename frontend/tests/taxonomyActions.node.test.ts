import assert from "node:assert/strict";
import { test } from "node:test";

import { seedPreviewMessage } from "../src/lib/taxonomyActions.ts";

test("seed preview counts extensions, groups and kept placements", () => {
  assert.equal(seedPreviewMessage({ added_count: 0, added: {} }), null);
  const m = seedPreviewMessage({ added_count: 3, added: { video: ["a", "b"], audio: ["c"] }, skipped: [{}] })!;
  assert.match(m, /3 new extensions across 2 groups/);
  assert.match(m, /1 stay where you placed/);
  assert.match(seedPreviewMessage({ added_count: 1, added: { g: ["x"] } })!, /1 new extension across 1 group\./);
});

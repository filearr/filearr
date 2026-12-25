import assert from "node:assert/strict";
import { test } from "node:test";

import { byDay, mergeArrivals } from "../src/lib/arrivals.ts";

const g = (day: string, folder: string, files: number) => ({ day, library_id: "l", folder, files, bytes: files * 10 });

test("a folder split over two pages is one line", () => {
  const first = [g("2026-12-25", "A", 2), g("2026-12-24", "B", 1)];
  const all = mergeArrivals(first, [g("2026-12-24", "B", 4), g("2026-12-24", "A", 1)]);
  assert.deepEqual(all.map((x) => [x.day, x.folder, x.files]), [
    ["2026-12-25", "A", 2], ["2026-12-24", "B", 5], ["2026-12-24", "A", 1],
  ]);
  assert.equal(first[1].files, 1);
});

test("days, newest first, with their totals", () => {
  const days = byDay([g("2026-12-24", "B", 1), g("2026-12-25", "A", 2), g("2026-12-24", "C", 3)]);
  assert.deepEqual(days.map((d) => [d.day, d.files, d.bytes, d.groups.length]), [
    ["2026-12-25", 2, 20, 1], ["2026-12-24", 4, 40, 2],
  ]);
});

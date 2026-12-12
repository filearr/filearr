// P9 ruling 11 (CLS budget): StateBlock's `reserve` and the kit Skeleton's
// line widths come from skeleton.ts, which is DOM-free so it runs on Node.

import assert from "node:assert/strict";
import { test } from "node:test";

import { reserveAttrs, skeletonLineWidths } from "../src/lib/ui/skeleton.ts";

test("reserveAttrs turns a px number into an inline min-height", () => {
  assert.deepEqual(reserveAttrs(240), { style: "min-height: 240px", class: "" });
});

test("reserveAttrs passes Tailwind min-height classes through as classes", () => {
  assert.deepEqual(reserveAttrs("min-h-72 lg:min-h-48"), { style: undefined, class: "min-h-72 lg:min-h-48" });
  assert.deepEqual(reserveAttrs("  min-h-svh "), { style: undefined, class: "min-h-svh" });
});

test("reserveAttrs reserves nothing without a value or for a non-positive number", () => {
  for (const v of [undefined, 0, -4, Number.NaN, "", "   "]) {
    assert.deepEqual(reserveAttrs(v), { style: undefined, class: "" }, String(v));
  }
});

test("reserveAttrs ignores classes that are not min-heights", () => {
  assert.deepEqual(reserveAttrs("min-h-40 bg-danger p-4"), { style: undefined, class: "min-h-40" });
  assert.deepEqual(reserveAttrs("16rem"), { style: undefined, class: "" });
});

test("skeletonLineWidths: full lines, the last one shorter, like a paragraph", () => {
  assert.deepEqual(skeletonLineWidths(1), ["w-full"]);
  assert.deepEqual(skeletonLineWidths(3), ["w-full", "w-full", "w-2/3"]);
});

test("skeletonLineWidths: at least one line, whole numbers only", () => {
  assert.deepEqual(skeletonLineWidths(0), ["w-full"]);
  assert.deepEqual(skeletonLineWidths(2.7), ["w-full", "w-2/3"]);
});

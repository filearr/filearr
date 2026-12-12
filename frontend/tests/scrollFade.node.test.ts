// SubNav fade edge: shown only while the strip overflows and is not scrolled
// to its end. scrollFade.ts is DOM-free.

import assert from "node:assert/strict";
import { test } from "node:test";

import { hasMoreToScroll } from "../src/lib/ui/scrollFade.ts";

test("no overflow: no fade", () => {
  assert.equal(hasMoreToScroll(300, 300, 0), false);
  assert.equal(hasMoreToScroll(200, 300, 0), false);
});

test("overflowing and at the start: fade", () => {
  assert.equal(hasMoreToScroll(500, 300, 0), true);
});

test("scrolled to the end (sub-pixel rounding tolerated): no fade", () => {
  assert.equal(hasMoreToScroll(500, 300, 200), false);
  assert.equal(hasMoreToScroll(500, 300, 199.5), false);
});

test("part-way: fade", () => {
  assert.equal(hasMoreToScroll(500, 300, 100), true);
});

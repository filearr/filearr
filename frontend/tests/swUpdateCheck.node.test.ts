// When an open tab asks the browser to look for a new service worker (P10
// ruling 5). Hash routing never navigates, so without these checks a tab left
// open across a deploy would never learn of it. DOM-free.

import assert from "node:assert/strict";
import { test } from "node:test";

import { SW_CHECK_INTERVAL_MS, SW_CHECK_MIN_GAP_MS, dueForUpdateCheck } from "../src/lib/swUpdateCheck.ts";

test("intervals: hourly, at most every 5 minutes on tab return", () => {
  assert.equal(SW_CHECK_INTERVAL_MS, 60 * 60_000);
  assert.equal(SW_CHECK_MIN_GAP_MS, 5 * 60_000);
});

test("dueForUpdateCheck: never checked -> due", () => {
  assert.equal(dueForUpdateCheck(null, 10), true);
});

test("dueForUpdateCheck: throttled inside the gap", () => {
  const t = 1_000_000;
  assert.equal(dueForUpdateCheck(t, t), false);
  assert.equal(dueForUpdateCheck(t, t + SW_CHECK_MIN_GAP_MS - 1), false);
});

test("dueForUpdateCheck: due once the gap has passed", () => {
  const t = 1_000_000;
  assert.equal(dueForUpdateCheck(t, t + SW_CHECK_MIN_GAP_MS), true);
});

test("dueForUpdateCheck: a clock that went backwards does not block checks", () => {
  assert.equal(dueForUpdateCheck(2_000_000, 1_000_000), true);
});

// Logs auto-refresh merges newer rows on top of already-loaded older pages.
import assert from "node:assert/strict";
import { test } from "node:test";

import { mergeLogRefresh } from "../src/lib/logsMerge.ts";

const row = (id: number) => ({ id, ts: "", source: "app" as const, level: "INFO", logger: "l", message: String(id), exc: null });
const ids = (rs: { id: number }[]) => rs.map((r) => r.id);

test("overlapping refresh prepends only the new rows and keeps older pages and cursor", () => {
  const existing = [row(10), row(9), row(8), row(7), row(6)];
  const fresh = [row(12), row(11), row(10), row(9)];
  const out = mergeLogRefresh(existing, 5, fresh, 9);
  assert.deepEqual(ids(out.rows), [12, 11, 10, 9, 8, 7, 6]);
  assert.equal(out.cursor, 5);
});

test("refresh with nothing new changes nothing", () => {
  const existing = [row(3), row(2), row(1)];
  const out = mergeLogRefresh(existing, null, [row(3), row(2)], 2);
  assert.deepEqual(ids(out.rows), [3, 2, 1]);
  assert.equal(out.cursor, null);
});

test("a gap (fresh page entirely newer than what we hold) replaces and adopts the fresh cursor", () => {
  const existing = [row(10), row(9)];
  const fresh = [row(30), row(29), row(28)];
  const out = mergeLogRefresh(existing, 8, fresh, 28);
  assert.deepEqual(ids(out.rows), [30, 29, 28]);
  assert.equal(out.cursor, 28);
});

test("empty existing takes the fresh page and cursor; duplicates never repeat", () => {
  const out = mergeLogRefresh([], null, [row(2), row(2), row(1)], 1);
  assert.deepEqual(ids(out.rows), [2, 1]);
  assert.equal(out.cursor, 1);
});

test("empty fresh page (filters match nothing) clears", () => {
  const out = mergeLogRefresh([row(5)], 4, [], null);
  assert.deepEqual(out.rows, []);
  assert.equal(out.cursor, null);
});

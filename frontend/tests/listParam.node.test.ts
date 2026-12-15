// Several values in one parameter: a directory name with a comma is one value.

import assert from "node:assert/strict";
import { test } from "node:test";

import { joinList, splitList } from "../src/lib/listParam.ts";
import { splitLocation } from "../src/lib/searchResults.ts";
import { liveness } from "../src/lib/agentsFleet.ts";

test("values survive the round trip, commas and backslashes included", () => {
  for (const v of [["Doe, John", "Roe, Jane"], ["CORP\\doe"], ["a\\,b", ","], ["plain", "two"], []]) {
    assert.deepEqual(splitList(joinList(v)), v, JSON.stringify(v));
  }
});

test("links made before the escaping still read the same", () => {
  assert.deepEqual(splitList("a, b,,c"), ["a", "b", "c"]);
  assert.deepEqual(splitList("CORP\\doe,S-1-5-21"), ["CORP\\doe", "S-1-5-21"]);
  assert.deepEqual(splitList(undefined), []);
});

test("a location keeps its last part", () => {
  assert.deepEqual(splitLocation("Films / A/B/c.mkv"), { head: "Films / A/B", tail: "/c.mkv" });
  assert.deepEqual(splitLocation("D:\\x\\y.mp4"), { head: "D:\\x", tail: "\\y.mp4" });
  assert.deepEqual(splitLocation("y.mp4"), { head: "", tail: "y.mp4" });
});

test("liveness: enrolled is not the same as reachable", () => {
  const now = Date.parse("2026-12-15T12:00:00Z");
  const ago = (min: number) => new Date(now - min * 60_000).toISOString();
  assert.equal(liveness("active", ago(1), now).label, "online");
  assert.equal(liveness("active", ago(60), now).label, "not responding");
  assert.equal(liveness("active", ago(18 * 24 * 60), now).label, "offline");
  assert.equal(liveness("active", null, now).label, "offline");
  assert.equal(liveness("pending", ago(1), now).label, "pending");
  assert.equal(liveness("revoked", ago(1), now).tone, "danger");
});

import assert from "node:assert/strict";
import { test } from "node:test";

import type { HealthCheck, HealthReport, HealthStatus } from "../src/lib/api.ts";
import { attentionList, headline, navBadge, placeFor, statusLabel } from "../src/lib/health.ts";
import { routeFromHash } from "../src/lib/routes.ts";

const finding = (status: HealthStatus, text: string) => ({ status, text, detail: "", since: null, warning_id: null, checked_url: null });
const check = (key: string, status: HealthStatus, findings: HealthCheck["findings"] = []): HealthCheck => ({
  key, title: key, status, summary: "", findings,
});
const report = (status: HealthStatus, checks: HealthCheck[]): HealthReport => ({
  status, checks, checked_at: "2026-12-16T12:00:00Z",
  attention: checks.reduce((n, c) => n + c.findings.length, 0),
});

const mixed = report("problem", [
  check("agents", "problem", [finding("problem", "a"), finding("warn", "b")]),
  check("scans", "problem", [finding("problem", "c")]),
  check("search", "ok"),
]);

test("problems come first, across checks, and keep their check", () => {
  assert.deepEqual(attentionList(mixed).map((f) => f.text), ["a", "c", "b"]);
  assert.equal(attentionList(mixed)[1].key, "scans");
});

test("a check that could not run is never reported as working", () => {
  assert.equal(headline(report("ok", [check("x", "ok")])), "Everything is working.");
  assert.equal(headline(report("unknown", [check("x", "unknown")])), "1 check could not run.");
  assert.equal(headline(mixed), "3 things need attention.");
  assert.equal(
    headline(report("warn", [check("x", "warn", [finding("warn", "a")]), check("y", "unknown")])),
    "1 thing needs attention. 1 check could not run.",
  );
});

test("the navigation count", () => {
  assert.equal(navBadge(null), null);
  assert.equal(navBadge(report("unknown", [check("x", "unknown")])), null);
  assert.deepEqual(navBadge(mixed), { count: 3, tone: "danger", spoken: "3 things need attention" });
  assert.equal(navBadge(report("warn", [check("x", "warn", [finding("warn", "a")])]))?.tone, "warn");
});

test("every check leads to a page that exists", () => {
  for (const key of ["worker", "search", "scans", "changes", "agents", "storage", "backups", "files", "alerts", "keys"]) {
    const place = placeFor(key);
    assert.ok(place, key);
    assert.notEqual(routeFromHash(place.href).page, "search", key);
  }
  assert.equal(placeFor("toString"), null);
  assert.equal(statusLabel("unknown").tone, "neutral");
});

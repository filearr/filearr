// Audit: the cursor belongs to the APPLIED filters; editing inputs changes nothing until Apply.
import assert from "node:assert/strict";
import { test } from "node:test";

import { auditQuery, eventTypeOptions, filtersKey, isoOrEmpty } from "../src/lib/auditFilters.ts";

test("filtersKey is stable and differs per filter", () => {
  const a = { event_type: "login_failure", since: "2026-01-01T00:00:00.000Z" };
  assert.equal(filtersKey(a), filtersKey({ since: "2026-01-01T00:00:00.000Z", event_type: "login_failure" }));
  assert.notEqual(filtersKey(a), filtersKey({ ...a, until: "2026-02-01T00:00:00.000Z" }));
  assert.notEqual(filtersKey(a), filtersKey({}));
  assert.equal(filtersKey({ event_type: "" }), filtersKey({}));
});

test("auditQuery uses the cursor only for the key it was issued under", () => {
  const applied = { event_type: "lockout" };
  const key = filtersKey(applied);
  const q = auditQuery(applied, { key, value: "c1" });
  assert.equal(q.cursor, "c1");
  assert.equal(q.event_type, "lockout");
  // Cursor from a previous filter set is dropped.
  assert.equal(auditQuery({ event_type: "logout" }, { key, value: "c1" }).cursor, undefined);
  assert.equal(auditQuery(applied, null).cursor, undefined);
});

test("isoOrEmpty", () => {
  assert.equal(isoOrEmpty(""), undefined);
  assert.equal(isoOrEmpty("nonsense"), undefined);
  assert.match(isoOrEmpty("2026-01-01T10:00") ?? "", /^2026-01-01T/);
});

test("eventTypeOptions keeps a vocabulary entry for the current filter", () => {
  assert.deepEqual(eventTypeOptions(["a", "b"], ""), ["a", "b"]);
  assert.deepEqual(eventTypeOptions(["a", "b"], "z"), ["z", "a", "b"]);
  assert.deepEqual(eventTypeOptions([], ""), []);
});

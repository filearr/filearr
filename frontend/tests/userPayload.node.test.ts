// I7 / M7: user admin. The details editor PATCHes only what changed (email is
// now editable), the password reset needs a matching confirmation, and the
// optimistic row edit is a pure array update the panel can revert.

import assert from "node:assert/strict";
import { test } from "node:test";

import type { AuthPrincipal } from "../src/lib/api";
import {
  buildUserDetailsPatch,
  detailsDraft,
  resetPasswordError,
  withRow,
} from "../src/lib/userPayload.ts";

function user(over: Partial<AuthPrincipal> = {}): AuthPrincipal {
  return {
    id: "u1",
    username: "alice",
    email: "alice@example.test",
    global_role: "user",
    kind: "user",
    disabled: false,
    display_name: "Alice",
    phone: null,
    session_inactivity_hours: null,
    session_ttl_hours: 12,
    ...over,
  };
}

test("unchanged draft → empty patch", () => {
  const u = user();
  assert.deepEqual(buildUserDetailsPatch(u, detailsDraft(u)), { patch: {}, errors: {} });
});

test("email is editable and trimmed; clearing sends an empty string", () => {
  const u = user();
  const d = { ...detailsDraft(u), email: "  a@b.test " };
  assert.deepEqual(buildUserDetailsPatch(u, d).patch, { email: "a@b.test" });
  assert.deepEqual(buildUserDetailsPatch(u, { ...d, email: "  " }).patch, { email: "" });
  assert.deepEqual(buildUserDetailsPatch(user({ email: null }), { ...detailsDraft(user({ email: null })), email: "" }).patch, {});
});

test("a malformed email is a field error and nothing is sent", () => {
  const u = user();
  const r = buildUserDetailsPatch(u, { ...detailsDraft(u), email: "not-an-email" });
  assert.ok(r.errors.email);
  assert.equal(r.patch, null);
});

test("timeouts: blank or 0 clears (sent as 0) only when an override exists", () => {
  const u = user();
  const d = detailsDraft(u);
  assert.equal(d.ttl, 12);
  assert.deepEqual(buildUserDetailsPatch(u, { ...d, ttl: null }).patch, { session_ttl_hours: 0 });
  assert.deepEqual(buildUserDetailsPatch(u, { ...d, ttl: 0 }).patch, { session_ttl_hours: 0 });
  assert.deepEqual(buildUserDetailsPatch(u, { ...d, idle: 0 }).patch, {}, "no override to clear");
  assert.deepEqual(buildUserDetailsPatch(u, { ...d, idle: 4 }).patch, { session_inactivity_hours: 4 });
});

test("a negative timeout is a field error", () => {
  const u = user();
  const r = buildUserDetailsPatch(u, { ...detailsDraft(u), idle: -1 });
  assert.ok(r.errors.idle);
  assert.equal(r.patch, null);
});

test("display name and phone are trimmed and compared to the stored value", () => {
  const u = user();
  const d = { ...detailsDraft(u), displayName: " Alice ", phone: " 555 " };
  assert.deepEqual(buildUserDetailsPatch(u, d).patch, { phone: "555" });
});

test("password reset: min 8 and a matching confirmation", () => {
  assert.match(resetPasswordError("short", "short"), /8/);
  assert.match(resetPasswordError("longenough", "longenougH"), /match/i);
  assert.equal(resetPasswordError("longenough", "longenough"), "");
});

test("withRow replaces one row without touching the others", () => {
  const rows = [user(), user({ id: "u2", username: "bob" })];
  const next = withRow(rows, "u2", { global_role: "admin" });
  assert.equal(next[1].global_role, "admin");
  assert.equal(next[0], rows[0]);
  assert.equal(rows[1].global_role, "user", "input not mutated");
  assert.equal(withRow(rows, "nope", { disabled: true }), rows);
});

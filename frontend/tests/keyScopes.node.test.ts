// I9: API-key scopes mirror the server's implication (admin ⇒ write ⇒ read),
// expanded at mint and in the verifier. The picker ticks the implied scopes and
// locks them, so what the form shows is what the key can do.

import assert from "node:assert/strict";
import { test } from "node:test";

import { KEY_SCOPES, expand, impliedBy, toggleScope } from "../src/lib/keyScopes.ts";

test("expand: write implies read, admin implies both, canonical order", () => {
  assert.deepEqual(expand(["write"]), ["read", "write"]);
  assert.deepEqual(expand(["admin"]), ["read", "write", "admin"]);
  assert.deepEqual(expand(["read"]), ["read"]);
  assert.deepEqual(expand(["admin", "read"]), ["read", "write", "admin"]);
  assert.deepEqual(expand([]), []);
});

test("expand: unknown scopes are dropped, duplicates collapse", () => {
  assert.deepEqual(expand(["write", "write", "bogus"]), ["read", "write"]);
  assert.deepEqual([...KEY_SCOPES], ["read", "write", "admin"]);
});

test("impliedBy names the higher scope that locks a box", () => {
  assert.equal(impliedBy("read", ["read", "write"]), "write");
  assert.equal(impliedBy("read", ["read", "write", "admin"]), "admin");
  assert.equal(impliedBy("write", ["read", "write", "admin"]), "admin");
  assert.equal(impliedBy("read", ["read"]), null);
  assert.equal(impliedBy("admin", ["read", "write", "admin"]), null);
});

test("ticking write ticks read; ticking admin ticks all", () => {
  assert.deepEqual(toggleScope([], "write", true), ["read", "write"]);
  assert.deepEqual(toggleScope(["read"], "admin", true), ["read", "write", "admin"]);
});

test("an implied scope cannot be unticked", () => {
  assert.deepEqual(toggleScope(["read", "write"], "read", false), ["read", "write"]);
  assert.deepEqual(toggleScope(["read", "write", "admin"], "write", false), ["read", "write", "admin"]);
});

test("unticking the top scope leaves the lower ones", () => {
  assert.deepEqual(toggleScope(["read", "write", "admin"], "admin", false), ["read", "write"]);
  assert.deepEqual(toggleScope(["read", "write"], "write", false), ["read"]);
  assert.deepEqual(toggleScope(["read"], "read", false), []);
});

test("a write-only selection never reaches the server unexpanded", () => {
  // Legacy state (e.g. seeded from an old key) is expanded on the next toggle.
  assert.deepEqual(toggleScope(["write"], "admin", false), ["read", "write"]);
});

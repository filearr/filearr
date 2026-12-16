// Agents → Fleet server sort (P9 T5, ruling 7): the sort lives in the hash
// query (`#/agents/fleet?sort=last_seen&order=desc`). Parse ignores anything
// unknown (falls back to the default order), serialise keeps the route and any
// other query params, and the API query only ever carries whitelisted values.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  AGENT_SORT_KEYS,
  agentsSortArgs,
  parseAgentsSort,
  reconcileFleetSort,
  sameSort,
  withAgentsSort,
} from "../src/lib/agentsSort.ts";

test("parse: a known key and order round-trip", () => {
  assert.deepEqual(parseAgentsSort("#/agents/fleet?sort=last_seen&order=desc"), {
    key: "last_seen",
    dir: "desc",
  });
  assert.deepEqual(parseAgentsSort("#/agents/fleet?sort=name&order=asc"), { key: "name", dir: "asc" });
  for (const key of AGENT_SORT_KEYS) {
    assert.deepEqual(parseAgentsSort(`#/agents/fleet?sort=${key}&order=desc`), { key, dir: "desc" });
  }
});

test("parse: no query, or no sort, is the default order", () => {
  assert.equal(parseAgentsSort("#/agents/fleet"), null);
  assert.equal(parseAgentsSort(""), null);
  assert.equal(parseAgentsSort("#/agents/fleet?"), null);
  assert.equal(parseAgentsSort("#/agents/fleet?order=desc"), null);
});

test("parse: an unknown key falls back to the default order", () => {
  for (const q of ["sort=bogus", "sort=NAME", "sort=online", "sort=", "sort=created_at", "sort=__proto__"]) {
    assert.equal(parseAgentsSort(`#/agents/fleet?${q}&order=desc`), null, q);
  }
});

test("parse: a known key with a missing or unknown order sorts ascending", () => {
  assert.deepEqual(parseAgentsSort("#/agents/fleet?sort=status"), { key: "status", dir: "asc" });
  assert.deepEqual(parseAgentsSort("#/agents/fleet?sort=status&order=DESC"), { key: "status", dir: "asc" });
  assert.deepEqual(parseAgentsSort("#/agents/fleet?sort=status&order=up"), { key: "status", dir: "asc" });
});

test("parse: other params and a sub-less hash", () => {
  assert.deepEqual(parseAgentsSort("#/agents?x=1&sort=version&order=desc"), { key: "version", dir: "desc" });
  assert.deepEqual(parseAgentsSort("#/agents/fleet?sort=hostname&order=desc&sort=bogus"), {
    key: "hostname",
    dir: "desc",
  });
});

test("withAgentsSort: writes sort and order, keeps the route", () => {
  assert.equal(
    withAgentsSort("#/agents/fleet", { key: "last_seen", dir: "desc" }),
    "#/agents/fleet?sort=last_seen&order=desc",
  );
  assert.equal(
    withAgentsSort("#/agents/fleet?sort=name&order=asc", { key: "platform", dir: "desc" }),
    "#/agents/fleet?sort=platform&order=desc",
  );
});

test("withAgentsSort: null drops the params (and an empty '?')", () => {
  assert.equal(withAgentsSort("#/agents/fleet?sort=name&order=asc", null), "#/agents/fleet");
  assert.equal(withAgentsSort("#/agents/fleet", null), "#/agents/fleet");
});

test("withAgentsSort: other query params survive", () => {
  assert.equal(
    withAgentsSort("#/agents/fleet?x=1&sort=name&order=asc", { key: "status", dir: "asc" }),
    "#/agents/fleet?x=1&sort=status&order=asc",
  );
  assert.equal(withAgentsSort("#/agents/fleet?x=1&sort=name", null), "#/agents/fleet?x=1");
});

test("round trip: parse(withAgentsSort(h, s)) === s", () => {
  for (const key of AGENT_SORT_KEYS) {
    for (const dir of ["asc", "desc"] as const) {
      assert.deepEqual(parseAgentsSort(withAgentsSort("#/agents/fleet", { key, dir })), { key, dir });
    }
  }
});

test("api args: whitelisted values only, none for the default order", () => {
  assert.deepEqual(agentsSortArgs(null), {});
  assert.deepEqual(agentsSortArgs({ key: "last_seen", dir: "desc" }), { sort: "last_seen", order: "desc" });
  assert.deepEqual(agentsSortArgs({ key: "bogus", dir: "asc" }), {});
  assert.deepEqual(agentsSortArgs({ key: "name", dir: "sideways" as "asc" }), { sort: "name", order: "asc" });
});

test("the keys are the server whitelist minus created_at (the default; no column)", () => {
  assert.deepEqual([...AGENT_SORT_KEYS].sort(), ["hostname", "last_seen", "name", "platform", "status", "version"]);
});

test("sameSort: same key and direction", () => {
  assert.equal(sameSort(null, null), true);
  assert.equal(sameSort({ key: "name", dir: "asc" }, { key: "name", dir: "asc" }), true);
  assert.equal(sameSort({ key: "name", dir: "asc" }, { key: "name", dir: "desc" }), false);
  assert.equal(sameSort({ key: "name", dir: "asc" }, null), false);
  assert.equal(sameSort(null, { key: "status", dir: "asc" }), false);
});

// P10 ruling 15: a SubNav round trip lands on bare `#/agents/fleet`; the sort
// the controller holds survives, written back to the hash (replaceState).
test("reconcile: a bare hash keeps the held sort and writes it back", () => {
  const held = { key: "last_seen", dir: "desc" } as const;
  assert.deepEqual(reconcileFleetSort("#/agents/fleet", held), {
    sort: held,
    writeHash: "#/agents/fleet?sort=last_seen&order=desc",
  });
  assert.deepEqual(reconcileFleetSort("#/agents/fleet?page=2", held), {
    sort: held,
    writeHash: "#/agents/fleet?page=2&sort=last_seen&order=desc",
  });
});

test("reconcile: a hash that names a sort wins, with nothing to write", () => {
  const held = { key: "name", dir: "asc" } as const;
  assert.deepEqual(reconcileFleetSort("#/agents/fleet?sort=status&order=desc", held), {
    sort: { key: "status", dir: "desc" },
    writeHash: null,
  });
  // An explicit but unknown sort is the default order, not "no sort query".
  assert.deepEqual(reconcileFleetSort("#/agents/fleet?sort=created_at", held), {
    sort: null,
    writeHash: null,
  });
});

test("reconcile: no held sort and a bare hash is the default order", () => {
  assert.deepEqual(reconcileFleetSort("#/agents/fleet", null), { sort: null, writeHash: null });
});

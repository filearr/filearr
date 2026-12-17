// Shell route metadata: hash → page mapping and per-page document titles.
// Runs on Node's built-in test runner (`npm test` from frontend/); routes.ts is
// DOM-free at import time so it loads without a browser.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  routeFromHash,
  pageTitle,
  browseHash,
  subHash,
  hashQuery,
  SUBROUTES,
  SUB_LABELS,
  subChange,
  type Page,
} from "../src/lib/routes.ts";

test("routeFromHash maps every plain route hash to its page", () => {
  const pages: Page[] = [
    "search",
    "libraries",
    "admin",
    "jobs",
    "alerts",
    "timeline",
    "reports",
    "agents",
    "taxonomy",
    "filter-builder",
    "help",
    "about",
    "account",
    "kit",
  ];
  for (const p of pages) {
    assert.deepEqual(routeFromHash(`#/${p}`), { page: p, sub: "", browseLib: "", browsePath: "" }, p);
  }
});

test("routeFromHash falls back to search for empty and unknown hashes", () => {
  const search = { page: "search", sub: "", browseLib: "", browsePath: "" };
  assert.deepEqual(routeFromHash(""), search);
  assert.deepEqual(routeFromHash("#/nope"), search);
  // A page without sub-routes takes no extra segment.
  assert.deepEqual(routeFromHash("#/libraries/extra"), search);
  assert.deepEqual(routeFromHash("#/nope/users"), search);
});

test("routeFromHash parses a browse hash", () => {
  assert.deepEqual(routeFromHash(browseHash("lib-1", "Movies/2024")), {
    page: "browse",
    sub: "",
    browseLib: "lib-1",
    browsePath: "Movies/2024",
  });
  assert.deepEqual(routeFromHash("#/browse/lib-2"), { page: "browse", sub: "", browseLib: "lib-2", browsePath: "" });
});

test("pageTitle labels the page and suffixes the app name", () => {
  assert.equal(pageTitle("search"), "Search · Filearr");
  assert.equal(pageTitle("filter-builder"), "Filter builder · Filearr");
  assert.equal(pageTitle("account"), "Account · Filearr");
  assert.equal(pageTitle("kit"), "UI kit · Filearr");
});

test("routeFromHash ignores a query string on a plain page route (M30)", () => {
  assert.deepEqual(routeFromHash("#/admin?tab=users"), { page: "admin", sub: "", browseLib: "", browsePath: "" });
  assert.deepEqual(routeFromHash("#/agents?x=1&y=2"), { page: "agents", sub: "", browseLib: "", browsePath: "" });
  assert.deepEqual(routeFromHash("#/jobs?"), { page: "jobs", sub: "", browseLib: "", browsePath: "" });
  assert.deepEqual(routeFromHash("#/filter-builder?q=a"), { page: "filter-builder", sub: "", browseLib: "", browsePath: "" });
});

test("routeFromHash keeps #/search?… and unknown names on search; bare browse stays search", () => {
  assert.equal(routeFromHash("#/search?q=cats&page=2").page, "search");
  assert.equal(routeFromHash("#/nope?x=1").page, "search");
  assert.equal(routeFromHash("#/browse?x=1").page, "search");
  assert.equal(routeFromHash("#/?admin").page, "search");
});

test("routeFromHash does not strip a ? inside an encoded browse path", () => {
  const r = routeFromHash(browseHash("lib1", "a?b/c"));
  assert.deepEqual(r, { page: "browse", sub: "", browseLib: "lib1", browsePath: "a?b/c" });
});

test("SUBROUTES and SUB_LABELS list the P9 sections in order", () => {
  assert.deepEqual(SUBROUTES.admin, ["users", "roles", "access", "keys", "auth", "sessions", "audit", "fields", "presets", "imports"]);
  assert.deepEqual(SUBROUTES.jobs, ["queues", "maintenance", "backups", "system"]);
  assert.deepEqual(SUBROUTES.agents, ["fleet", "enroll", "groups", "rollouts"]);
  assert.deepEqual(Object.keys(SUBROUTES).sort(), ["admin", "agents", "jobs"]);
  for (const [page, subs] of Object.entries(SUBROUTES)) {
    for (const s of subs) assert.ok(SUB_LABELS[s], `${page}/${s} has a label`);
  }
  assert.equal(SUB_LABELS.auth, "Sign-in");
  assert.equal(SUB_LABELS.fields, "Custom fields");
  assert.equal(SUB_LABELS.enroll, "Enrollment");
});

test("routeFromHash parses a known sub on a sub-routed page", () => {
  assert.deepEqual(routeFromHash("#/admin/users"), { page: "admin", sub: "users", browseLib: "", browsePath: "" });
  assert.deepEqual(routeFromHash("#/jobs/backups"), { page: "jobs", sub: "backups", browseLib: "", browsePath: "" });
  assert.deepEqual(routeFromHash("#/agents/rollouts"), { page: "agents", sub: "rollouts", browseLib: "", browsePath: "" });
});

test("routeFromHash: a bare page or an unknown sub keeps the page with an empty sub", () => {
  assert.deepEqual(routeFromHash("#/admin"), { page: "admin", sub: "", browseLib: "", browsePath: "" });
  assert.deepEqual(routeFromHash("#/admin/"), { page: "admin", sub: "", browseLib: "", browsePath: "" });
  assert.deepEqual(routeFromHash("#/admin/extra"), { page: "admin", sub: "", browseLib: "", browsePath: "" });
  // A sub of another page is not a sub of this one.
  assert.deepEqual(routeFromHash("#/admin/fleet"), { page: "admin", sub: "", browseLib: "", browsePath: "" });
  assert.deepEqual(routeFromHash("#/jobs/users/more"), { page: "jobs", sub: "", browseLib: "", browsePath: "" });
  // Prototype keys are not subs.
  assert.equal(routeFromHash("#/admin/constructor").sub, "");
});

test("routeFromHash ignores a ?query after a sub", () => {
  assert.deepEqual(routeFromHash("#/agents/fleet?sort=x"), { page: "agents", sub: "fleet", browseLib: "", browsePath: "" });
  assert.deepEqual(routeFromHash("#/admin/audit?"), { page: "admin", sub: "audit", browseLib: "", browsePath: "" });
  assert.deepEqual(routeFromHash("#/admin?x=1/users"), { page: "admin", sub: "", browseLib: "", browsePath: "" });
});

test("routeFromHash decodes percent-encoded segments; malformed ones are unknown", () => {
  assert.equal(routeFromHash("#/admin/us%65rs").sub, "users");
  assert.equal(routeFromHash("#/%61dmin/users").page, "admin");
  assert.deepEqual(routeFromHash("#/admin/%E0%A4%A"), { page: "admin", sub: "", browseLib: "", browsePath: "" });
  assert.equal(routeFromHash("#/%E0%A4%A").page, "search");
});

test("routeFromHash leaves browse routes to their own parser", () => {
  assert.deepEqual(routeFromHash("#/browse/lib-1/users"), { page: "browse", sub: "", browseLib: "lib-1", browsePath: "users" });
  assert.deepEqual(routeFromHash(browseHash("lib-1", "a/b?c")), { page: "browse", sub: "", browseLib: "lib-1", browsePath: "a/b?c" });
});

test("subHash builds the canonical hash and round-trips", () => {
  assert.equal(subHash("admin", "users"), "#/admin/users");
  assert.equal(subHash("agents", "enroll"), "#/agents/enroll");
  for (const [page, subs] of Object.entries(SUBROUTES) as [Page, readonly string[]][]) {
    for (const s of subs) assert.deepEqual(routeFromHash(subHash(page, s as never)), { page, sub: s, browseLib: "", browsePath: "" });
  }
});

test("hashQuery keeps the ?query of a hash, or nothing", () => {
  assert.equal(hashQuery("#/agents?sort=x"), "?sort=x");
  assert.equal(hashQuery("#/agents/fleet?sort=x&y=1"), "?sort=x&y=1");
  assert.equal(hashQuery("#/agents"), "");
  assert.equal(hashQuery(""), "");
});

test("pageTitle with a sub reads Sub · Page · Filearr", () => {
  assert.equal(pageTitle("admin", "users"), "Users · Admin · Filearr");
  assert.equal(pageTitle("admin", "auth"), "Sign-in · Admin · Filearr");
  assert.equal(pageTitle("jobs", "system"), "System · Jobs · Filearr");
  assert.equal(pageTitle("agents", "enroll"), "Enrollment · Agents · Filearr");
  // No sub (or an empty one) keeps the page-only title.
  assert.equal(pageTitle("admin"), "Admin · Filearr");
  assert.equal(pageTitle("admin", ""), "Admin · Filearr");
});

// subChange: whether a shown-section change announces and moves focus.
test("subChange: the first section shown records it without announcing", () => {
  const r = subChange(null, { page: "admin", sub: "users", nav: 1 }, true);
  assert.equal(r.announce, false);
  assert.deepEqual(r.seen, { page: "admin", sub: "users", nav: 1 });
});

test("subChange: a hash navigation to another section of the same page announces", () => {
  const r = subChange({ page: "admin", sub: "users", nav: 1 }, { page: "admin", sub: "roles", nav: 2 }, true);
  assert.equal(r.announce, true);
  assert.deepEqual(r.seen, { page: "admin", sub: "roles", nav: 2 });
});

test("subChange: a section change without a navigation (me re-probed) is silent", () => {
  const r = subChange({ page: "admin", sub: "users", nav: 3 }, { page: "admin", sub: "fields", nav: 3 }, true);
  assert.equal(r.announce, false);
  assert.deepEqual(r.seen, { page: "admin", sub: "fields", nav: 3 });
});

test("subChange: a page change is the page effect's, not a section change", () => {
  const r = subChange({ page: "admin", sub: "users", nav: 1 }, { page: "jobs", sub: "queues", nav: 2 }, true);
  assert.equal(r.announce, false);
});

test("subChange: same section after a navigation (query change) is silent", () => {
  const r = subChange({ page: "admin", sub: "audit", nav: 1 }, { page: "admin", sub: "audit", nav: 2 }, true);
  assert.equal(r.announce, false);
});

test("subChange: no section, or not ready, forgets the last one", () => {
  const prev = { page: "admin", sub: "users", nav: 1 } as const;
  assert.deepEqual(subChange(prev, { page: "search", sub: null, nav: 2 }, true), { seen: null, announce: false });
  assert.deepEqual(subChange(prev, { page: "admin", sub: "roles", nav: 2 }, false), { seen: null, announce: false });
});

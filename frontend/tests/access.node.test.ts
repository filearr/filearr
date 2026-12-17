// access.ts: the single page/panel → capability table. DOM-free.
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  PAGE_ACCESS,
  PANEL_ACCESS,
  SUB_PANEL,
  allowedSubs,
  canOpenPage,
  canOpenSub,
  canSeePanel,
  firstAllowedSub,
  hasCapability,
  type PanelKey,
} from "../src/lib/access.ts";
import { SUBROUTES, type Page, type SubKey } from "../src/lib/routes.ts";
import type { AuthPrincipal } from "../src/lib/api.ts";

const who = (global_role: string, scopes?: string[]) => ({ global_role, scopes }) as AuthPrincipal;
const admin = who("admin", ["read", "write", "admin"]);
const editor = who("editor", ["read", "write"]);
const viewer = who("viewer", ["read"]);
const customAdmin = who("ops", ["read", "admin"]);
const legacyAdmin = who("admin"); // payload without scopes falls back to role

test("admin pages and every admin panel are open only to admin principals", () => {
  const adminOnly = (Object.keys(PANEL_ACCESS) as PanelKey[]).filter((k) => PANEL_ACCESS[k] !== "write");
  for (const me of [viewer, editor]) {
    assert.equal(canOpenPage("admin", me), false);
    assert.equal(canOpenPage("agents", me), false);
    for (const k of adminOnly) assert.equal(canSeePanel(k, me), false, k);
  }
  for (const me of [admin, customAdmin, legacyAdmin]) {
    assert.equal(canOpenPage("admin", me), true);
    assert.equal(canOpenPage("agents", me), true);
    for (const k of Object.keys(PANEL_ACCESS) as PanelKey[]) assert.equal(canSeePanel(k, me), true, k);
  }
});

test("pages not in the table are open to everyone", () => {
  for (const p of ["search", "libraries", "jobs", "alerts", "browse", "timeline", "reports", "help", "about", "account"] as const) {
    assert.equal(PAGE_ACCESS[p], undefined, p);
    assert.equal(canOpenPage(p, viewer), true, p);
  }
});

test("auth disabled keeps admin capabilities visible but not session-only panels", () => {
  assert.equal(canOpenPage("admin", null, true), true);
  assert.equal(canOpenPage("agents", null, true), true);
  assert.equal(canSeePanel("rbac", null, true), true);
  assert.equal(canSeePanel("logs", null, true), true);
  assert.equal(canSeePanel("customFields", null, true), true);
  assert.equal(canSeePanel("users", null, true), false);
  assert.equal(canSeePanel("audit", null, true), false);
});

test("a signed-out principal with auth enabled sees nothing gated", () => {
  assert.equal(canOpenPage("admin", null, false), false);
  assert.equal(hasCapability("admin", undefined, false), false);
});

test("backups and alert channels/rules are admin-only panels (F2)", () => {
  // GET /system/backups, GET /alert-channels and GET /alert-rules are all
  // require_scope("admin"); alert events + summary stay readable.
  assert.equal(PANEL_ACCESS.backups, "admin");
  assert.equal(PANEL_ACCESS.alertConfig, "admin");
  for (const me of [viewer, editor]) {
    assert.equal(canSeePanel("backups", me), false);
    assert.equal(canSeePanel("alertConfig", me), false);
  }
  assert.equal(canSeePanel("backups", admin), true);
  assert.equal(canSeePanel("alertConfig", customAdmin), true);
  // Auth off: the server lets everything through, so the panels show.
  assert.equal(canSeePanel("backups", null, true), true);
  assert.equal(canSeePanel("alertConfig", null, true), true);
});

test("Jobs page operator controls are admin-only (review focus 2)", () => {
  // run-now/edit schedule (/system/maintenance/{key}[/run]), queue priority
  // (/system/jobs/priority), reap (/system/jobs/reap), clear failed
  // (/system/jobs/clear-failed) and maintenance mode (PUT
  // /system/maintenance-mode) all require_scope("admin").
  assert.equal(PANEL_ACCESS.jobControls, "admin");
  for (const me of [viewer, editor]) assert.equal(canSeePanel("jobControls", me), false);
  assert.equal(canSeePanel("jobControls", admin), true);
  assert.equal(canSeePanel("jobControls", null, true), true);
});


test("report schedule writes need the write scope; the channel list stays admin-only", () => {
  // POST/PATCH/DELETE /report-schedules are require_scope("write"); the
  // delivery-channel picker lists /alert-channels, which is admin.
  assert.equal(PANEL_ACCESS.reportSchedulesEdit, "write");
  assert.equal(canSeePanel("reportSchedulesEdit", viewer), false);
  assert.equal(canSeePanel("reportSchedulesEdit", editor), true);
  assert.equal(canSeePanel("reportSchedulesEdit", admin), true);
  assert.equal(canSeePanel("reportSchedulesEdit", customAdmin), true);
  assert.equal(canSeePanel("reportSchedulesEdit", null, true), true);
  assert.equal(canSeePanel("reportSchedulesEdit", null, false), false);
  for (const me of [viewer, editor]) assert.equal(canSeePanel("alertConfig", me), false);
});

test("SUB_PANEL has an entry for every sub, and nothing else", () => {
  const expected = (Object.entries(SUBROUTES) as [Page, readonly string[]][]).flatMap(([p, subs]) => subs.map((s) => `${p}/${s}`));
  assert.deepEqual(Object.keys(SUB_PANEL).sort(), expected.sort());
  for (const panels of Object.values(SUB_PANEL)) {
    if (panels === null) continue;
    assert.ok(panels.length > 0);
    for (const k of panels) assert.ok(Object.hasOwn(PANEL_ACCESS, k), k);
  }
});

test("SUB_PANEL reuses the panel keys AdminPage and JobsPage gate on", () => {
  assert.deepEqual(SUB_PANEL["admin/users"], ["users"]);
  assert.deepEqual(SUB_PANEL["admin/roles"], ["roles"]);
  assert.deepEqual(SUB_PANEL["admin/access"], ["rbac"]);
  assert.deepEqual(SUB_PANEL["admin/keys"], ["llmKeys", "apiKeys", "serviceAccounts"]);
  assert.deepEqual(SUB_PANEL["admin/auth"], ["authProviders"]);
  assert.deepEqual(SUB_PANEL["admin/sessions"], ["sessionsAdmin"]);
  assert.deepEqual(SUB_PANEL["admin/audit"], ["audit"]);
  assert.deepEqual(SUB_PANEL["admin/fields"], ["customFields"]);
  assert.deepEqual(SUB_PANEL["admin/presets"], ["presets"]);
  assert.deepEqual(SUB_PANEL["admin/imports"], ["importConnections"]);
  assert.equal(SUB_PANEL["jobs/queues"], null);
  assert.equal(SUB_PANEL["jobs/maintenance"], null);
  assert.deepEqual(SUB_PANEL["jobs/backups"], ["backups"]);
  assert.equal(SUB_PANEL["jobs/system"], null);
  for (const s of SUBROUTES.agents ?? []) assert.equal(SUB_PANEL[`agents/${s}` as SubKey], null, s);
});

test("viewer and editor: Jobs minus backups; no Admin or Agents subs", () => {
  for (const me of [viewer, editor]) {
    assert.deepEqual(allowedSubs("jobs", me), ["queues", "maintenance", "system"]);
    assert.equal(canOpenSub("jobs", "backups", me), false);
    assert.equal(canOpenSub("jobs", "queues", me), true);
    assert.equal(firstAllowedSub("jobs", me), "queues");
    assert.deepEqual(allowedSubs("admin", me), []);
    assert.equal(firstAllowedSub("admin", me), null);
    assert.equal(canOpenSub("admin", "users", me), false);
    // Agents subs are open to anyone who may open the page, and nobody else.
    assert.equal(canOpenSub("agents", "fleet", me), false);
    assert.equal(firstAllowedSub("agents", me), null);
  }
});

test("admin principals may open every sub; the first is the default", () => {
  for (const me of [admin, customAdmin, legacyAdmin]) {
    for (const [p, subs] of Object.entries(SUBROUTES) as [Page, readonly string[]][]) {
      assert.deepEqual(allowedSubs(p, me), subs, p);
      for (const s of subs) assert.equal(canOpenSub(p, s, me), true, `${p}/${s}`);
    }
    assert.equal(firstAllowedSub("admin", me), "users");
    assert.equal(firstAllowedSub("jobs", me), "queues");
    assert.equal(firstAllowedSub("agents", me), "fleet");
  }
});

test("auth disabled hides the session-admin subs", () => {
  assert.deepEqual(allowedSubs("admin", null, true), ["access", "keys", "fields", "presets", "imports"]);
  assert.equal(firstAllowedSub("admin", null, true), "access");
  for (const s of ["users", "roles", "auth", "sessions", "audit"]) assert.equal(canOpenSub("admin", s, null, true), false, s);
  assert.deepEqual(allowedSubs("jobs", null, true), ["queues", "maintenance", "backups", "system"]);
  assert.equal(firstAllowedSub("agents", null, true), "fleet");
  // Signed out with auth on: nothing.
  assert.equal(firstAllowedSub("admin", null, false), null);
});

test("unknown subs, other pages' subs and pages without subs are never open", () => {
  assert.equal(canOpenSub("admin", "nope", admin), false);
  assert.equal(canOpenSub("admin", "fleet", admin), false);
  assert.equal(canOpenSub("admin", "", admin), false);
  assert.equal(canOpenSub("admin", "constructor", admin), false);
  assert.equal(canOpenSub("search", "users", admin), false);
  assert.deepEqual(allowedSubs("search", admin), []);
  assert.equal(firstAllowedSub("libraries", admin), null);
});

test("the Libraries page offers scans to writers and changes to admins", () => {
  assert.deepEqual([viewer, editor, admin].map((me) => canSeePanel("libraryScan", me)), [false, true, true]);
  assert.deepEqual([viewer, editor, admin].map((me) => canSeePanel("libraryManage", me)), [false, false, true]);
  assert.equal(canSeePanel("libraryManage", null, true), true);
});

// access.ts: the single page/panel → capability table. DOM-free.
import assert from "node:assert/strict";
import { test } from "node:test";

import { PAGE_ACCESS, PANEL_ACCESS, canOpenPage, canSeePanel, hasCapability, type PanelKey } from "../src/lib/access.ts";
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

// Config-group dialog payloads (P8 Task 9): the form <-> settings round trip
// (C3 number nulls, I20 inventory explicit-disable), the save body (I19
// description clearing, if_version = latest_version, changed-fields only so a
// metadata edit is never a publish, I26 supersede_rollout), the 409 reading
// (version_conflict / rollout_active) and the reorder id list (I19c).

import assert from "node:assert/strict";
import { test } from "node:test";

import type { ConfigGroupOut, GroupSettings } from "../src/lib/api";
import { ApiError } from "../src/lib/apiErrors.ts";
import {
  blankGroupForm,
  buildSettings,
  emitsInventory,
  groupConflict,
  groupSaveBody,
  groupToForm,
  reorderedIds,
  sameDoc,
  settingsToForm,
} from "../src/lib/configGroupPayload.ts";

function group(over: Partial<ConfigGroupOut> = {}): ConfigGroupOut {
  return {
    id: "G1",
    name: "Servers",
    description: "the rack",
    settings: {},
    policy: {},
    priority: 100,
    is_system: false,
    current_version: 3,
    latest_version: 4,
    member_count: 7,
    active_rollout: null,
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
    ...over,
  };
}

function conflict(detail: unknown, status = 409): ApiError {
  return new ApiError(status, JSON.stringify({ detail }));
}

// --- settings <-> form -------------------------------------------------------

test("settingsToForm/buildSettings round-trip a full settings document", () => {
  const s: GroupSettings = {
    log_level: "debug",
    web_ui_enabled: true,
    local_access_enabled: false,
    inventory: {
      enabled: true,
      collectors: ["permissions", "shares"],
      schedule_cron: "0 2 * * *",
      schedule_tz: "Europe/Berlin",
      paths: ["D:\\", "E:\\data"],
      preset: "windows",
      inherit_scan_paths: true,
      max_entries: 250000,
      permissions: {
        enabled: true,
        resolve_names: false,
        include_inherited: true,
        include_effective_access: false,
        exclude_well_known: true,
        collect_share_acls: true,
        exclude_principals: ["S-1-5-18"],
        audit: { enabled: true, retain_snapshots: 5, alert_on_change: true, watch_paths: ["D:\\x"] },
      },
    },
    scan_selections: [
      { enabled: true, preset: "media", paths: ["/a"], include_regex: ["x"], exclude_regex: ["y"] },
      { enabled: false },
    ],
  };
  const f = { ...blankGroupForm(), ...settingsToForm(s) };
  assert.ok(sameDoc(buildSettings(f, ["permissions", "shares"]), s));
});

test("an emptied max-entries box is null, never a string trim", () => {
  const f = { ...blankGroupForm(), ...settingsToForm({ inventory: { enabled: true, collectors: [] } }) };
  assert.equal(f.invMaxEntries, null);
  f.invMaxEntries = null;
  assert.equal(buildSettings(f, []).inventory?.max_entries, undefined);
  f.invMaxEntries = 5000;
  assert.equal(buildSettings(f, []).inventory?.max_entries, 5000);
  f.invMaxEntries = 12; // out of range: dropped (the save validator says why)
  assert.equal(buildSettings(f, []).inventory?.max_entries, undefined);
});

test("I20: an all-off stored inventory block round-trips as an explicit disable", () => {
  const stored: GroupSettings = {
    inventory: { enabled: false, collectors: [], paths: ["D:\\"], preset: "windows", max_entries: 2000 },
  };
  const f = groupToForm(group({ settings: stored }));
  assert.equal(f.invWrite, true);
  assert.deepEqual(buildSettings(f, []), stored);
  // Unticking every field still writes `enabled: false` while the block is kept.
  f.invPathsText = "";
  f.invPreset = "";
  f.invMaxEntries = null;
  assert.deepEqual(buildSettings(f, []), { inventory: { enabled: false, collectors: [] } });
  // Dropping the block is an explicit act.
  f.invWrite = false;
  assert.deepEqual(buildSettings(f, []), {});
});

test("I20: any non-default inventory field writes the block, even with inventory off", () => {
  const f = blankGroupForm();
  assert.equal(emitsInventory(f, []), false);
  // The create form pre-ticks inherit-scan-paths: alone it must not write a
  // block (that would switch off a lower group's inventory for shared members).
  assert.equal(f.invInheritScanPaths, true);
  assert.deepEqual(buildSettings(f, []), {});
  f.invPathsText = "D:\\";
  assert.equal(emitsInventory(f, []), true);
  assert.deepEqual(buildSettings(f, []), {
    inventory: { enabled: false, collectors: [], paths: ["D:\\"], inherit_scan_paths: true },
  });
  const g = blankGroupForm();
  g.invMaxEntries = 3000;
  assert.equal(emitsInventory(g, []), true);
  const h = blankGroupForm();
  h.invPreset = "windows";
  assert.equal(emitsInventory(h, []), true);
  const k = blankGroupForm();
  k.invWrite = true;
  assert.deepEqual(buildSettings(k, []), {
    inventory: { enabled: false, collectors: [], inherit_scan_paths: true },
  });
});

test("a schedule zone without a cron is not written", () => {
  const f = blankGroupForm();
  f.inventoryEnabled = true;
  f.invScheduleTz = "agent";
  assert.equal(buildSettings(f, []).inventory?.schedule_tz, undefined);
  f.invScheduleCron = " 0 1 * * * ";
  assert.equal(buildSettings(f, []).inventory?.schedule_cron, "0 1 * * *");
  assert.equal(buildSettings(f, []).inventory?.schedule_tz, "agent");
});

test("groupToForm seeds if_version from latest_version, not current_version", () => {
  const f = groupToForm(group());
  assert.equal(f.currentVersion, 3);
  assert.equal(f.latestVersion, 4);
  assert.equal(f.description, "the rack");
});

// --- save body ---------------------------------------------------------------

test("create body: trimmed name, blank description is null", () => {
  const f = blankGroupForm();
  f.name = "  Edge ";
  f.description = "  ";
  const r = groupSaveBody(f, { collectors: [], mode: "now" });
  assert.equal(r.kind, "create");
  if (r.kind !== "create") return;
  assert.equal(r.body.name, "Edge");
  assert.equal(r.body.description, null);
  assert.equal(r.body.priority, 100);
  assert.deepEqual(r.body.settings, {});
  assert.deepEqual(r.body.policy, {});
});

test("I19: clearing the description sends an explicit null with if_version", () => {
  const f = groupToForm(group());
  f.description = "   ";
  const r = groupSaveBody(f, { collectors: [], mode: "now" });
  assert.equal(r.kind, "update");
  if (r.kind !== "update") return;
  assert.deepEqual(r.body, { if_version: 4, description: null });
  assert.equal(r.publishes, false);
});

test("an untouched edit sends only the precondition and publishes nothing", () => {
  const g = group({
    settings: { log_level: "info", inventory: { enabled: false, collectors: [] } },
    policy: { scan_cron: "0 3 * * *", future_key: { a: 1 } },
  });
  const r = groupSaveBody(groupToForm(g), { collectors: [], mode: "now" });
  assert.equal(r.kind, "update");
  if (r.kind !== "update") return;
  assert.deepEqual(r.body, { if_version: 4 });
  assert.equal(r.publishes, false);
});

test("I1: a non-canonical stored document is not a change; a metadata edit leaves it verbatim", () => {
  // Written by a script or an older console, not in this form's shape.
  const settings = {
    scan_selections: [{ paths: ["/a"] }],
    inventory: {
      paths: [],
      permissions: { enabled: true, exclude_principals: [] },
    },
  } as GroupSettings;
  const policy = { scan_cron: "0 3 * * *", exclude_globs: [], future_key: null } as unknown as ConfigGroupOut["policy"];
  const f = groupToForm(group({ settings, policy }));
  f.description = "new words";
  const r = groupSaveBody(f, { collectors: [], mode: "now" });
  if (r.kind !== "update") throw new Error("update expected");
  assert.equal(r.publishes, false);
  assert.deepEqual(r.body, { if_version: 4, description: "new words" });
  // A real change still publishes (the rebuilt document, as before).
  f.logLevel = "debug";
  const r2 = groupSaveBody(f, { collectors: [], mode: "now" });
  if (r2.kind !== "update") throw new Error("update expected");
  assert.equal(r2.publishes, true);
  assert.equal(r2.body.settings?.log_level, "debug");
});

test("I1: a stored empty scan_selections list round-trips as []", () => {
  const f = groupToForm(group({ settings: { scan_selections: [] } }));
  assert.deepEqual(buildSettings(f, []), { scan_selections: [] });
  // Removing a stored non-empty list still means "not set here".
  const g = groupToForm(group({ settings: { scan_selections: [{ enabled: true }] } }));
  g.selections = [];
  assert.deepEqual(buildSettings(g, []), {});
  assert.deepEqual(buildSettings(blankGroupForm(), []), {});
});

test("the collector catalogue's order is not a document change", () => {
  const g = group({ settings: { inventory: { enabled: true, collectors: ["shares", "permissions"] } } });
  const r = groupSaveBody(groupToForm(g), { collectors: ["permissions", "shares"], mode: "now" });
  if (r.kind !== "update") throw new Error("update expected");
  assert.equal(r.publishes, false);
  const r2 = groupSaveBody(groupToForm(g), { collectors: ["permissions"], mode: "now" });
  if (r2.kind !== "update") throw new Error("update expected");
  assert.equal(r2.publishes, true);
  assert.deepEqual(r2.body.settings?.inventory?.collectors, ["permissions"]);
});

test("a document change publishes settings + policy, with the note; metadata only when changed", () => {
  const f = groupToForm(group({ settings: { log_level: "info" } }));
  f.logLevel = "debug";
  f.note = "  louder ";
  const r = groupSaveBody(f, { collectors: [], mode: "now" });
  if (r.kind !== "update") throw new Error("update expected");
  assert.equal(r.publishes, true);
  assert.deepEqual(r.body, {
    if_version: 4,
    settings: { log_level: "debug" },
    policy: {},
    note: "louder",
  });
});

test("name and priority are sent when changed, never for Global", () => {
  const f = groupToForm(group());
  f.name = "Racks";
  f.priority = 120;
  const r = groupSaveBody(f, { collectors: [], mode: "now" });
  if (r.kind !== "update") throw new Error("update expected");
  assert.equal(r.body.name, "Racks");
  assert.equal(r.body.priority, 120);
  const gl = groupToForm(group({ is_system: true, name: "Global", priority: 0 }));
  gl.name = "Other";
  gl.priority = 9;
  const r2 = groupSaveBody(gl, { collectors: [], mode: "now" });
  if (r2.kind !== "update") throw new Error("update expected");
  assert.equal("name" in r2.body, false);
  assert.equal("priority" in r2.body, false);
});

test("a rollout always sends the document, and supersede is opt-in", () => {
  const f = groupToForm(group());
  const tiers = [{ percent: 100, delay_minutes: 0 }];
  const r = groupSaveBody(f, { collectors: [], mode: "rollout", tiers, startsAt: null });
  if (r.kind !== "update") throw new Error("update expected");
  assert.equal(r.publishes, true);
  assert.deepEqual(r.body.rollout, { tiers, starts_at: null });
  assert.equal("supersede_rollout" in r.body, false);
  const s = groupSaveBody(f, { collectors: [], mode: "rollout", tiers, startsAt: null, supersede: true });
  if (s.kind !== "update") throw new Error("update expected");
  assert.equal(s.body.supersede_rollout, true);
});

test("sameDoc ignores key order and null-valued keys, not empty lists", () => {
  assert.ok(sameDoc({ a: 1, b: { c: [1, 2], d: null } }, { b: { c: [1, 2] }, a: 1 }));
  assert.ok(!sameDoc({ inventory: { collectors: [] } }, { inventory: {} }));
  assert.ok(!sameDoc({ a: [1, 2] }, { a: [2, 1] }));
});

// --- 409s --------------------------------------------------------------------

test("groupConflict reads version_conflict and rollout_active, nothing else", () => {
  assert.deepEqual(
    groupConflict(conflict({ code: "version_conflict", message: "m", current_version: 6, latest_version: 6 })),
    { kind: "version", latest: 6 },
  );
  assert.deepEqual(
    groupConflict(
      conflict({
        code: "rollout_active",
        message: "m",
        rollout_id: "R1",
        target_version: 5,
        rollout_status: "running",
      }),
    ),
    { kind: "rollout", targetVersion: 5, status: "running" },
  );
  assert.equal(groupConflict(conflict("config group name already exists")), null);
  assert.equal(groupConflict(new Error("x")), null);
  // A version conflict with no number still reads as a conflict.
  assert.deepEqual(groupConflict(conflict({ code: "version_conflict", message: "m" })), {
    kind: "version",
    latest: null,
  });
});

// --- reorder -----------------------------------------------------------------

const ordered = [
  group({ id: "GL", is_system: true, priority: 0 }),
  group({ id: "A", priority: 100 }),
  group({ id: "B", priority: 100 }),
  group({ id: "C", priority: 150 }),
];

test("reorderedIds swaps neighbours in the full non-system list (ties irrelevant)", () => {
  assert.deepEqual(reorderedIds(ordered, "B", -1), ["B", "A", "C"]);
  assert.deepEqual(reorderedIds(ordered, "B", 1), ["A", "C", "B"]);
  assert.equal(reorderedIds(ordered, "A", -1), null);
  assert.equal(reorderedIds(ordered, "C", 1), null);
  assert.equal(reorderedIds(ordered, "GL", 1), null);
  assert.equal(reorderedIds(ordered, "nope", 1), null);
});

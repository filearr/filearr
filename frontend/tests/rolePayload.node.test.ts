// I8: the role form's draft → API body. After a client-side clone the edited
// scopes/actions are sent explicitly and `clone_from` is never sent, so the
// stored permissions are the ones on screen. A new role starts from the API's
// default ceiling. M11: builtin edit warning. P8 checklist: changed-fields
// PATCH and field errors from 409/422.

import assert from "node:assert/strict";
import { test } from "node:test";

import { ApiError } from "../src/lib/apiErrors.ts";
import type { RoleDef } from "../src/lib/api";
import {
  DEFAULT_CEILING,
  buildRoleCreate,
  buildRolePatch,
  builtinEditWarning,
  ceilingWarning,
  cloneInto,
  draftFromRole,
  newRoleDraft,
  roleServerErrors,
} from "../src/lib/rolePayload.ts";

function role(over: Partial<RoleDef> = {}): RoleDef {
  return {
    name: "viewer",
    display_name: "Viewer",
    description: "Read-only",
    builtin: true,
    scopes: ["read"],
    ceiling_actions: ["search_metadata", "search_content"],
    bypass: false,
    users: 3,
    ...over,
  };
}

const err = (status: number, detail: unknown) => new ApiError(status, JSON.stringify({ detail }));

test("a new role starts from the API default ceiling and read scope", () => {
  assert.deepEqual(DEFAULT_CEILING, ["search_metadata", "search_content"]);
  const d = newRoleDraft();
  assert.deepEqual(d.scopes, ["read"]);
  assert.deepEqual(d.actions, DEFAULT_CEILING);
  d.actions.push("download");
  assert.deepEqual(DEFAULT_CEILING, ["search_metadata", "search_content"], "not aliased");
});

test("clone, then edit: the edited permissions are sent, clone_from never is", () => {
  let d = newRoleDraft();
  d.name = " Curator ";
  d.displayName = " Curator ";
  d = cloneInto(d, role());
  assert.deepEqual(d.actions, ["search_metadata", "search_content"]);
  assert.equal(d.description, "Read-only", "blank description takes the source's");
  d.actions = [...d.actions, "download"];
  const body = buildRoleCreate(d);
  assert.equal("clone_from" in body, false);
  assert.deepEqual(body, {
    name: "curator",
    display_name: "Curator",
    description: "Read-only",
    scopes: ["read"],
    ceiling_actions: ["download", "search_content", "search_metadata"],
  });
});

test("clone keeps a description the operator already typed", () => {
  const d = { ...newRoleDraft(), description: "mine" };
  assert.equal(cloneInto(d, role()).description, "mine");
});

test("create expands scopes the way the server stores them", () => {
  const d = { ...newRoleDraft(), name: "ops", displayName: "Ops", scopes: ["write" as const] };
  assert.deepEqual(buildRoleCreate(d).scopes, ["read", "write"]);
});

test("patch sends only changed fields; set order is not a change", () => {
  const r = role({ ceiling_actions: ["search_content", "search_metadata"] });
  const d = draftFromRole(r);
  assert.deepEqual(buildRolePatch(r, d), {});
  d.actions = ["search_metadata", "search_content"];
  assert.deepEqual(buildRolePatch(r, d), {});
  d.description = "  Read-only  ";
  assert.deepEqual(buildRolePatch(r, d), {});
  d.displayName = "Viewers";
  d.actions = [...d.actions, "download"];
  assert.deepEqual(buildRolePatch(r, d), {
    display_name: "Viewers",
    ceiling_actions: ["download", "search_content", "search_metadata"],
  });
});

test("patch sends scopes expanded when they change", () => {
  const r = role();
  const d = draftFromRole(r);
  d.scopes = ["admin"];
  assert.deepEqual(buildRolePatch(r, d), { scopes: ["read", "write", "admin"] });
});

test("an empty ceiling warns (does not block) unless the role bypasses it", () => {
  const d = { ...newRoleDraft(), actions: [] as string[] };
  assert.match(ceilingWarning(d), /sees nothing|no actions/i);
  assert.equal(ceilingWarning({ ...d, scopes: ["read", "write", "admin"] }), "");
  assert.equal(ceilingWarning(newRoleDraft()), "");
});

test("builtin edit warning names the users it affects", () => {
  assert.match(builtinEditWarning(role({ users: 3 })), /builtin/i);
  assert.match(builtinEditWarning(role({ users: 3 })), /3 users/);
  assert.match(builtinEditWarning(role({ users: 1 })), /1 user\b/);
  assert.equal(builtinEditWarning(role({ builtin: false })), "");
});

test("server errors: 409 duplicate name and 422 name rule land on the name field", () => {
  assert.deepEqual(roleServerErrors(err(409, "role 'ops' already exists")), {
    fields: { name: "role 'ops' already exists" },
    message: null,
  });
  const r422 = roleServerErrors(err(422, "role name must be 2-32 chars"));
  assert.equal(r422.fields.name, "role name must be 2-32 chars");
  assert.equal(r422.message, null);
});

test("server errors: pydantic loc maps to the field, the rest is a banner", () => {
  const r = roleServerErrors(
    err(422, [
      { loc: ["body", "display_name"], msg: "String should have at least 1 character" },
      { loc: ["body", "other"], msg: "nope" },
    ]),
  );
  assert.equal(r.fields.display_name, "String should have at least 1 character");
  assert.ok(r.message);
});

test("server errors: a structured 409 (last_admin) is a banner, not a field", () => {
  const r = roleServerErrors(err(409, { code: "last_admin", message: "Nobody could administer this." }));
  assert.deepEqual(r.fields, {});
  assert.equal(r.message, "Nobody could administer this.");
});

test("server errors: 422 unknown scope/action is a banner", () => {
  const r = roleServerErrors(err(422, "unknown action(s): ['x']"));
  assert.deepEqual(r.fields, {});
  assert.equal(r.message, "unknown action(s): ['x']");
});

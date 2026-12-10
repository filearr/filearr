import assert from "node:assert/strict";
import { test } from "node:test";

import { ceilingHint, ceilingProblem, rolesAllowing } from "../src/lib/rbacGrants.ts";

const C = { admin: ["read", "write", "delete"], user: ["read", "write"], viewer: ["read"] };

test("rolesAllowing lists roles whose ceiling has the action", () => {
  assert.deepEqual(rolesAllowing(C, "write"), ["admin", "user"]);
  assert.deepEqual(rolesAllowing(C, "nope"), []);
});

test("ceilingProblem flags only known roles over their ceiling", () => {
  assert.equal(ceilingProblem(C, "viewer", "read"), null);
  assert.match(ceilingProblem(C, "viewer", "write")!, /Roles that can: admin, user/);
  assert.equal(ceilingProblem(C, "custom", "delete"), null);
  assert.equal(ceilingProblem(C, null, "delete"), null);
});

test("ceilingHint", () => {
  assert.equal(ceilingHint(C, "delete"), "Within the ceiling of: admin.");
  assert.match(ceilingHint(C, "zzz"), /No role/);
});

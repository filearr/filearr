// The live-region announcer: clear, then set on a later task; a newer call
// cancels an older one still pending, so the last message is the one read.

import assert from "node:assert/strict";
import { test, mock } from "node:test";

import { makeAnnouncer } from "../src/lib/announcer.ts";

function harness() {
  const writes: string[] = [];
  mock.timers.enable({ apis: ["setTimeout"] });
  const announce = makeAnnouncer((t) => writes.push(t));
  return { writes, announce };
}

test("announce clears first, then writes the message on a later task", (t) => {
  const { writes, announce } = harness();
  t.after(() => mock.timers.reset());
  announce("Users");
  assert.deepEqual(writes, [""]);
  mock.timers.tick(0);
  assert.deepEqual(writes, ["", "Users"]);
});

test("an identical repeat is cleared and written again", (t) => {
  const { writes, announce } = harness();
  t.after(() => mock.timers.reset());
  announce("Saved");
  mock.timers.tick(0);
  announce("Saved");
  mock.timers.tick(0);
  assert.deepEqual(writes, ["", "Saved", "", "Saved"]);
});

test("a newer call cancels the pending older one", (t) => {
  const { writes, announce } = harness();
  t.after(() => mock.timers.reset());
  announce("Jobs page");
  announce("Queues");
  mock.timers.tick(0);
  // The older timer never fires: no stale "Jobs page" lands after "Queues".
  assert.deepEqual(writes, ["", "", "Queues"]);
});

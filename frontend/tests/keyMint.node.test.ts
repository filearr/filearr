// I11 / M9 / M10: key mint helpers. The owner select defaults to the first
// ENABLED service account and keeps a still-valid pick; a revoke that 404s is
// "already gone"; the LLM mint form sends the optional MintRequest fields
// (libraries, content_access, reveal_paths, rate_limit, path_scope) validated.

import assert from "node:assert/strict";
import { test } from "node:test";

import { ApiError } from "../src/lib/apiErrors.ts";
import type { ServiceAccountOut } from "../src/lib/api";
import { NEW_ACCOUNT, buildLlmMint, isAlreadyGone, newLlmMintDraft, pickOwner, runMint, type MintFlow } from "../src/lib/keyMint.ts";

function acct(id: string, disabled = false): ServiceAccountOut {
  return {
    id,
    name: id,
    description: null,
    disabled,
    created_at: "2026-01-01T00:00:00Z",
    key_count: 0,
    llm_key_count: 0,
    last_used_at: null,
  };
}

test("pickOwner: first enabled account by default", () => {
  assert.equal(pickOwner([acct("a", true), acct("b"), acct("c")], ""), "b");
  assert.equal(pickOwner([acct("a", true)], ""), "");
  assert.equal(pickOwner([], ""), "");
});

test("pickOwner: keeps a valid pick and the new-account choice", () => {
  assert.equal(pickOwner([acct("a"), acct("b")], "b"), "b");
  assert.equal(pickOwner([acct("a")], NEW_ACCOUNT), NEW_ACCOUNT);
});

test("pickOwner: a pick that became disabled or vanished moves to the first enabled", () => {
  assert.equal(pickOwner([acct("a"), acct("b", true)], "b"), "a");
  assert.equal(pickOwner([acct("a")], "gone"), "a");
});

test("isAlreadyGone: only a 404 ApiError", () => {
  assert.equal(isAlreadyGone(new ApiError(404, "{}")), true);
  assert.equal(isAlreadyGone(new ApiError(409, "{}")), false);
  assert.equal(isAlreadyGone(new Error("x")), false);
});

test("minimal LLM mint: only the required fields plus explicit nulls for defaults", () => {
  const d = { ...newLlmMintDraft("librarian"), name: " bot " };
  assert.deepEqual(buildLlmMint(d), {
    body: {
      name: "bot",
      role: "librarian",
      path_scope: null,
      libraries: null,
      content_access: null,
      reveal_paths: null,
      rate_limit: null,
      expires_days: null,
    },
    errors: {},
  });
});

test("LLM mint carries libraries, content/reveal overrides and rate limit", () => {
  const d = {
    ...newLlmMintDraft("librarian"),
    name: "bot",
    libraries: ["L2", "L1", "L2"],
    contentAccess: "deny" as const,
    revealPaths: "allow" as const,
    rateLimit: 120,
    expires: 30,
    pathScope: " lib_0190f2c34d5e7abc8def1234567890ab.movies ",
  };
  assert.deepEqual(buildLlmMint(d).body, {
    name: "bot",
    role: "librarian",
    path_scope: "lib_0190f2c34d5e7abc8def1234567890ab.movies",
    libraries: ["L1", "L2"],
    content_access: false,
    reveal_paths: true,
    rate_limit: 120,
    expires_days: 30,
  });
});

test("LLM mint validation: name, rate limit 1–6000 whole, expiry 1–3650, ltree path", () => {
  const base = { ...newLlmMintDraft("librarian"), name: "bot" };
  assert.ok(buildLlmMint({ ...base, name: " " }).errors.name);
  assert.ok(buildLlmMint({ ...base, rateLimit: 0 }).errors.rate_limit);
  assert.ok(buildLlmMint({ ...base, rateLimit: 6001 }).errors.rate_limit);
  assert.ok(buildLlmMint({ ...base, rateLimit: 1.5 }).errors.rate_limit);
  assert.ok(buildLlmMint({ ...base, expires: 0 }).errors.expires);
  assert.ok(buildLlmMint({ ...base, pathScope: "/data/media" }).errors.path_scope);
  assert.ok(buildLlmMint({ ...base, pathScope: "a..b" }).errors.path_scope);
  // Ledger 91: the server only accepts a scope rooted at a library label.
  assert.ok(buildLlmMint({ ...base, pathScope: "movies.hd" }).errors.path_scope);
  assert.ok(buildLlmMint({ ...base, pathScope: "lib_0190F2C34D5E7ABC8DEF1234567890AB" }).errors.path_scope);
  assert.equal(buildLlmMint({ ...base, pathScope: "/data/media" }).body, null);
  assert.deepEqual(buildLlmMint({ ...base, rateLimit: 6000 }).errors, {});
});


// Ledger 88/89: the mint flow — one at a time, never silently drops a secret.
function fakeFlow(over: Partial<MintFlow<string>> = {}) {
  const log: string[] = [];
  let busy = false;
  const flow: MintFlow<string> = {
    busy: () => busy,
    setBusy: (b) => {
      busy = b;
      log.push(`busy:${b}`);
    },
    unsavedSecret: () => false,
    confirmReplace: async () => {
      log.push("confirm");
      return true;
    },
    gone: () => false,
    discard: async (k) => {
      log.push(`discard:${k}`);
    },
    ...over,
  };
  return { flow, log, isBusy: () => busy };
}

test("runMint: a second submit while one is in flight does nothing", async () => {
  const { flow, isBusy } = fakeFlow();
  let release!: (v: string) => void;
  let calls = 0;
  const run = () => {
    calls++;
    return new Promise<string | null>((r) => (release = r));
  };
  const first = runMint(flow, run);
  assert.equal(isBusy(), true);
  assert.deepEqual(await runMint(flow, run), { kind: "skipped" });
  assert.equal(calls, 1);
  release("k1");
  assert.deepEqual(await first, { kind: "minted", key: "k1" });
  assert.equal(isBusy(), false);
});

test("runMint: an unsaved key on screen asks before minting another", async () => {
  const declined = fakeFlow({ unsavedSecret: () => true, confirmReplace: async () => false });
  let ran = false;
  const r = await runMint(declined.flow, async () => {
    ran = true;
    return "k";
  });
  assert.deepEqual(r, { kind: "skipped" });
  assert.equal(ran, false);
  const accepted = fakeFlow({ unsavedSecret: () => true });
  assert.deepEqual(await runMint(accepted.flow, async () => "k2"), { kind: "minted", key: "k2" });
  assert.ok(accepted.log.includes("confirm"));
  // Nothing on screen: no question.
  const plain = fakeFlow();
  await runMint(plain.flow, async () => "k3");
  assert.ok(!plain.log.includes("confirm"));
});

test("runMint: a key minted after the panel went away is discarded, not lost", async () => {
  let gone = false;
  const { flow, log } = fakeFlow({ gone: () => gone });
  const r = runMint(flow, async () => {
    gone = true; // the operator navigated away mid-request
    return "k-orphan";
  });
  assert.deepEqual(await r, { kind: "discarded", key: "k-orphan" });
  assert.ok(log.includes("discard:k-orphan"));
});

test("runMint: validation stops (null) and errors still clear busy", async () => {
  const a = fakeFlow();
  assert.deepEqual(await runMint(a.flow, async () => null), { kind: "skipped" });
  assert.equal(a.isBusy(), false);
  const b = fakeFlow();
  await assert.rejects(runMint(b.flow, async () => {
    throw new Error("boom");
  }));
  assert.equal(b.isBusy(), false);
});

// The error log ends up in public bug reports, so nothing private may be in it.
import assert from "node:assert/strict";
import { test } from "node:test";

import { describeError, logError, loggedErrors } from "../src/lib/errorLog.ts";
import { redact } from "../src/lib/redact.ts";

test("searches, folder paths and credentials are removed", () => {
  for (const [text, want] of [
    ["GET /api/v1/search?q=secret&page=2 failed", "GET /api/v1/search failed"],
    ["at load (http://h:8484/assets/x.js?v=abc:10:5)", "at load (http://h:8484/assets/x.js:10:5)"],
    ["Did it work? No.", "Did it work? No."],
    ["at #/browse/lib1/home%2Fme%2Ftaxes now", "at #/browse/lib1/… now"],
    ["(#/browse/lib1/a%2Fb)", "(#/browse/lib1/…)"],
    ["bad token=abc123 here", "bad token=[redacted] here"],
    ["Authorization: Bearer abc.def.ghi", "Authorization: [redacted]"],
    ['{"api_key":"abc","x":1}', '{"api_key":"[redacted]","x":1}'],
    ["X-Api-Key: abc123", "X-Api-Key: [redacted]"],
    ["Cookie: a=b; c=d", "Cookie: [redacted]"],
    ["GET https://bob:pa55@host.lan/x failed", "GET https://[redacted]@host.lan/x failed"],
    ["monkey=banana", "monkey=banana"],
    ["Unexpected token: <", "Unexpected token: <"],
  ]) {
    assert.equal(redact(text), want);
  }
});

test("a logged error is redacted, also where it happened", () => {
  logError("#/browse/lib1/home%2Fme%2Ftaxes", new Error("password=hunter2"));
  const e = loggedErrors().at(-1)!;
  assert.equal(e.where, "#/browse/lib1/…");
  assert.equal(e.message, "Error: password=[redacted]");
});

test("an object that is no error is never written out", () => {
  assert.equal(describeError({ user: "someone@example.com" }), "an object was thrown");
  assert.equal(describeError(null), "null");
});

test("a huge message is cheap", () => {
  const t = performance.now();
  assert.ok(describeError("token".repeat(500_000)).length <= 501);
  assert.ok(performance.now() - t < 200);
});

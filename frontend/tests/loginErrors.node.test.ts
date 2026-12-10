// Login/bootstrap error mapping, SSO reasons and bootstrap validation.
import assert from "node:assert/strict";
import { test } from "node:test";

import { ApiError, NetworkError } from "../src/lib/apiErrors.ts";
import { bootstrapFieldErrors, loginErrorMessage, ssoErrorMessage, takeSsoError } from "../src/lib/loginErrors.ts";

const err = (status: number, detail: unknown, retry: number | null = null) =>
  new ApiError(status, JSON.stringify({ detail }), retry);

test("bad password (401) and disabled account (403) read differently", () => {
  const bad = loginErrorMessage(err(401, "Invalid username or password"));
  const disabled = loginErrorMessage(err(403, "Forbidden"));
  assert.match(bad, /Invalid username or password/);
  assert.match(disabled, /disabled|not allowed/i);
  assert.notEqual(bad, disabled);
});

test("lockout, outage and network are not reported as a wrong password", () => {
  assert.match(loginErrorMessage(err(429, "Too many failed attempts. Try again later.", 90)), /90 s/);
  assert.doesNotMatch(loginErrorMessage(err(500, "boom")), /Invalid username/);
  assert.doesNotMatch(loginErrorMessage(new NetworkError(new TypeError("x"))), /Invalid username/);
  assert.match(loginErrorMessage(new NetworkError(new TypeError("x"))), /reach the server/);
});

test("bootstrap field errors: confirm mismatch and short password block the request", () => {
  assert.deepEqual(bootstrapFieldErrors("admin", "longenough", "longenough"), {});
  assert.equal(bootstrapFieldErrors("admin", "longenough", "different").confirm, "Passwords do not match.");
  assert.match(bootstrapFieldErrors("admin", "short", "short").password ?? "", /at least 8/);
  assert.match(bootstrapFieldErrors("  ", "longenough", "longenough").username ?? "", /required/i);
});

test("known SSO reasons map to sentences, unknown fall back to generic", () => {
  assert.match(ssoErrorMessage("disabled"), /disabled/i);
  assert.match(ssoErrorMessage("no_account"), /no account|not linked|administrator/i);
  assert.match(ssoErrorMessage("expired_state"), /expired|again/i);
  const generic = ssoErrorMessage("totally_new_reason");
  assert.match(generic, /did not complete/);
  assert.equal(ssoErrorMessage(""), generic);
  // The raw token is never echoed (it is server-chosen but not user language).
  assert.doesNotMatch(generic, /totally_new_reason/);
});

test("takeSsoError reads the param and returns the query without it", () => {
  assert.deepEqual(takeSsoError("?sso_error=disabled&x=1"), { reason: "disabled", search: "?x=1" });
  assert.deepEqual(takeSsoError("?sso_error=bad_state"), { reason: "bad_state", search: "" });
  assert.deepEqual(takeSsoError("?x=1"), { reason: null, search: "?x=1" });
  assert.deepEqual(takeSsoError(""), { reason: null, search: "" });
});

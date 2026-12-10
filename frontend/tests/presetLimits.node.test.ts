import assert from "node:assert/strict";
import { test } from "node:test";

import { MAX_PATTERNS, MAX_PATTERN_LENGTH, checkPatterns } from "../src/lib/presetLimits.ts";

test("blank lines and comments are not patterns", () => {
  const r = checkPatterns("*.cr2\n\n# note\n  RAW/  \n");
  assert.deepEqual(r.patterns, ["*.cr2", "RAW/"]);
  assert.deepEqual(r.errors, []);
});

test("500 patterns pass, 501 fail", () => {
  const mk = (n: number) => Array.from({ length: n }, (_, i) => `p${i}`).join("\n");
  assert.equal(checkPatterns(mk(MAX_PATTERNS)).errors.length, 0);
  assert.equal(checkPatterns(mk(MAX_PATTERNS + 1)).errors.length, 1);
});

test("512-char pattern passes, 513 fails and names the line", () => {
  assert.equal(checkPatterns("a".repeat(MAX_PATTERN_LENGTH)).errors.length, 0);
  const r = checkPatterns(`ok\n${"a".repeat(MAX_PATTERN_LENGTH + 1)}`);
  assert.equal(r.errors.length, 1);
  assert.match(r.errors[0], /Pattern 2 is 513/);
});

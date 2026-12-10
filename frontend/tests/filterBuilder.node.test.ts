// Pure-codec tests for the visual filter builder (FIX-14).
//
// Runs on Node's built-in test runner with native TypeScript type-stripping
// (Node >=22.18): `npm test` from frontend/. No bundler / DOM needed — this
// exercises the DOM-free rows<->DSL codec in ../src/lib/filterBuilder.ts.
//
// NB: a bare directory (`node --test tests/`) does NOT work — Node tries to
// load the directory as a module. The npm script passes a QUOTED glob
// (`node --test "tests/**/*.test.ts"`) which Node expands itself, so it behaves
// the same under sh on CI and cmd on Windows.
//
// Focus: the codec is TOTAL and compiles the VALID SUBSET of rows —
//   * incomplete rows (empty value/key) are excluded, never throw;
//   * a `<input type="number">` binding gives a NUMBER (or null), which must not
//     crash the codec (the FIX-14 root cause: `.trim()` on a number);
//   * malformed values (invalid) are excluded too, but reported distinctly from
//     incomplete ones;
//   * a mix of valid + incomplete/invalid compiles exactly the valid rows.

import assert from "node:assert/strict";
import { test } from "node:test";

import {
  newCondition,
  conditionToDsl,
  conditionsToDsl,
  validateCondition,
  type Condition,
} from "../src/lib/filterBuilder.ts";

function row(field: Condition["field"], patch: Partial<Condition> = {}): Condition {
  return Object.assign(newCondition(field), patch);
}

test("empty value => incomplete, excluded, no throw", () => {
  const c = row("size", { op: ">", unit: "M", value: "" });
  assert.equal(validateCondition(c).state, "incomplete");
  assert.equal(conditionToDsl(c), null);
});

test("number-typed value (from <input type=number>) does not throw and compiles", () => {
  // Svelte binds a NUMBER, not a string — the exact FIX-14 crash input.
  const c = row("size", { op: ">", unit: "G", value: 1 as unknown as string });
  assert.equal(validateCondition(c).state, "ok");
  assert.equal(conditionToDsl(c), "size:>1G");
});

test("null value (empty number input) is incomplete, not a crash", () => {
  const c = row("size", { op: ">", unit: "M", value: null as unknown as string });
  assert.equal(validateCondition(c).state, "incomplete");
  assert.equal(conditionToDsl(c), null);
});

test("malformed size (non-integer) => invalid, excluded", () => {
  const c = row("size", { op: ">", unit: "M", value: "1.5" });
  assert.equal(validateCondition(c).state, "invalid");
  assert.equal(conditionToDsl(c), null);
});

test("modified relative number compiles; empty is incomplete", () => {
  const ok = row("modified", { op: ">", unit: "d", dateMode: "relative", value: 7 as unknown as string });
  assert.equal(conditionToDsl(ok), "modified:>7d");
  const empty = row("modified", { op: ">", unit: "d", dateMode: "relative", value: "" });
  assert.equal(validateCondition(empty).state, "incomplete");
  assert.equal(conditionToDsl(empty), null);
});

test("modified absolute requires YYYY-MM-DD", () => {
  const good = row("modified", { op: ">=", dateMode: "absolute", value: "2025-01-01" });
  assert.equal(conditionToDsl(good), "modified:>=2025-01-01");
  const bad = row("modified", { op: ">=", dateMode: "absolute", value: "2025" });
  assert.equal(validateCondition(bad).state, "invalid");
});

test("range needs both bounds; partial is incomplete", () => {
  const partial = row("size", { op: "range", unit: "M", value: 100 as unknown as string, value2: "" });
  assert.equal(validateCondition(partial).state, "incomplete");
  assert.equal(conditionToDsl(partial), null);
  const full = row("size", { op: "range", unit: "M", value: 100 as unknown as string, value2: 4000 as unknown as string });
  assert.equal(conditionToDsl(full), "size:100M..4000M");
});

test("mixed valid + incomplete/invalid compiles ONLY the valid subset", () => {
  const rows: Condition[] = [
    row("kind", { value: "video" }),                                   // valid
    row("size", { op: ">", unit: "G", value: 1 as unknown as string }),// valid (number)
    row("modified", { op: ">", unit: "d", value: "" }),                // incomplete
    row("size", { op: ">", unit: "M", value: "abc" }),                 // invalid
    row("tag", { value: "archived", op: "is_not" }),                   // valid (negated)
  ];
  assert.equal(conditionsToDsl(rows), "kind:video size:>1G -tag:archived");
});

test("zero valid rows compiles to empty string, never throws", () => {
  const rows: Condition[] = [
    row("size", { op: ">", unit: "M", value: "" }),
    row("modified", { op: ">", unit: "d", value: null as unknown as string }),
  ];
  assert.equal(conditionsToDsl(rows), "");
});

test("meta requires key AND value; distinct hints", () => {
  const noKey = row("meta", { op: ">=", key: "", value: "1080" });
  assert.equal(validateCondition(noKey).state, "incomplete");
  const noVal = row("meta", { op: ">=", key: "height", value: "" });
  assert.equal(validateCondition(noVal).state, "incomplete");
  const good = row("meta", { op: ">=", key: "height", value: "1080" });
  assert.equal(conditionToDsl(good), "meta.height:>=1080");
});

// ---------------------------------------------------------------------------
// P8 Task 7 (I22 / I23 / M17)
// ---------------------------------------------------------------------------
import {
  CODEC_VECTORS,
  conditionsToSearchParams,
  describeUnmapped,
  dslToRows,
  reportColumnsFromPreview,
} from "../src/lib/filterBuilder.ts";
import { SEARCH_PARAM_NAMES } from "../src/lib/searchparams.ts";
import { applyParamsPure } from "../src/lib/searchState.ts";
import { setSearchNotice, takeSearchNotice } from "../src/lib/handoff.ts";

test("I22: kind maps to file_category, group to file_group (not `type`)", () => {
  const { params, unmapped } = conditionsToSearchParams([
    row("kind", { op: "is", value: "video" }),
    row("group", { op: "is", value: "raw-photo" }),
  ]);
  assert.equal(params.file_category, "video");
  assert.equal(params.file_group, "raw-photo");
  assert.equal("type" in params, false);
  assert.equal(unmapped.length, 0);
});

test("I22: every key the mapper can emit is in the Search vocabulary and accepted by Search", () => {
  const all: Condition[] = [
    row("text", { value: "invoice" }),
    row("kind", { op: "is", value: "video" }),
    row("group", { op: "is", value: "mkv" }),
    row("ext", { op: "is", value: "mp4" }),
    row("tag", { op: "is", value: "a" }),
    row("hash", { value: "ABCDEF0123456789" }),
    row("size", { op: "range", unit: "M", value: "1", value2: "5" }),
    row("modified", { op: ">", unit: "d", value: "7" }),
    row("modified", { op: "<", unit: "d", value: "1" }),
  ];
  const { params, unmapped } = conditionsToSearchParams(all, 1_700_000_000_000);
  assert.equal(unmapped.length, 0);
  for (const k of Object.keys(params)) assert.ok(SEARCH_PARAM_NAMES.includes(k), `${k} not in vocabulary`);
  for (const k of ["q", "file_category", "file_group", "extension", "tags", "hash", "size_gte", "size_lte", "mtime_gte", "mtime_lte"])
    assert.ok(k in params, `${k} expected`);
  const applied = applyParamsPure(params, { size: null, mtime: null });
  assert.deepEqual(applied.invalid, []);
  assert.equal(applied.searchable, true);
  assert.deepEqual(applied.state.selectedCategories, ["video"]);
});

test("I22: unmappable conditions are reported, never silently dropped or overwritten", () => {
  const rows = [
    row("kind", { op: "is", value: "video" }),
    row("kind", { op: "is", value: "audio" }), // second, different: AND of two cats
    row("kind", { op: "is", value: "video" }), // same: fine
    row("kind", { op: "is_not", value: "sample" }),
    row("path", { op: "matches", value: "*/x/*" }),
    row("meta", { op: "=", key: "height", value: "1080" }),
    row("tag", { op: "is", value: "a,b" }),
    row("ext", { op: "is", value: "mp4;mkv" }),
  ];
  const { params, unmapped } = conditionsToSearchParams(rows);
  assert.equal(params.file_category, "video");
  assert.equal(unmapped.length, 6);
  assert.deepEqual(describeUnmapped(unmapped).slice(0, 2), ["kind:audio", "-kind:sample"]);
});

test("I22: size bounds combine to the tightest, not last-wins", () => {
  const { params } = conditionsToSearchParams([
    row("size", { op: ">=", unit: "K", value: "10" }),
    row("size", { op: ">=", unit: "K", value: "20" }),
    row("size", { op: "<=", unit: "K", value: "90" }),
    row("size", { op: "<=", unit: "K", value: "50" }),
  ]);
  assert.equal(params.size_gte, String(20 * 1024));
  assert.equal(params.size_lte, String(50 * 1024));
});

test("I22: search notice handoff is one-shot", () => {
  setSearchNotice(["path:x", "created:>1d"]);
  assert.deepEqual(takeSearchNotice(), ["path:x", "created:>1d"]);
  assert.deepEqual(takeSearchNotice(), []);
  setSearchNotice([]);
  assert.deepEqual(takeSearchNotice(), []);
});

test("I23: a value with a double quote is invalid (the grammar has no escape), never emitted", () => {
  for (const f of ["text", "tag", "path"] as const) {
    const c = row(f, { op: defaultOpFor(f), value: 'a"b' });
    assert.equal(validateCondition(c).state, "invalid", f);
    assert.equal(conditionToDsl(c), null, f);
  }
  const m = row("cf", { op: "=", key: "shelf", value: 'x"y' });
  assert.equal(validateCondition(m).state, "invalid");
  assert.equal(conditionsToDsl([m, row("text", { value: "ok" })]), "ok");
});

function defaultOpFor(f: Condition["field"]): Condition["op"] {
  return newCondition(f).op;
}

test("I23: meta/cf values with whitespace are quoted", () => {
  assert.equal(conditionToDsl(row("cf", { op: "=", key: "shelf", value: "Top Floor" })), 'cf.shelf:"Top Floor"');
  assert.equal(conditionToDsl(row("meta", { op: ">", key: "title", value: "a b" })), 'meta.title:>"a b"');
  assert.equal(
    conditionToDsl(row("cf", { op: "range", key: "name", value: "a b", value2: "c d" })),
    'cf.name:"a b".."c d"',
  );
  // a literal that starts with a comparator char keeps op "=" explicit
  assert.equal(conditionToDsl(row("meta", { op: "=", key: "t", value: ">5" })), "meta.t:=>5");
});

test("I23: meta/cf key is lower-cased and validated against the parser regex", () => {
  assert.equal(conditionToDsl(row("meta", { op: ">=", key: "Height", value: "1080" })), "meta.height:>=1080");
  assert.equal(conditionToDsl(row("meta", { op: "=", key: "exif.*", value: "canon" })), "meta.exif.*:canon");
  for (const bad of ["a b", "a-b", ".a", "a.", "a..b", "*.a", "x".repeat(65)]) {
    const c = row("meta", { op: "=", key: bad, value: "1" });
    assert.equal(validateCondition(c).state, "invalid", bad);
    assert.equal(conditionToDsl(c), null, bad);
  }
});

test("I23: ext list is emitted verbatim; quoted values decode back (round-trip)", () => {
  assert.equal(conditionToDsl(row("ext", { op: "is", value: ".MP4; mkv" })), "ext:MP4;mkv");
});

const NEW_VECTORS = [
  'cf.shelf:"Top Floor"',
  'meta.title:>"a b"',
  'cf.name:"a b".."c d"',
  "meta.*:1080p",
  "meta.exif.*:canon",
  "meta.t:=>5",
  '"a b" -tag:"x y"',
  'path:"*/a b/*" kind:video',
];

test("I23: codec vectors round-trip through the DSL parser mirror (dslToRows -> conditionsToDsl)", () => {
  for (const { dsl } of CODEC_VECTORS) {
    const r = dslToRows(dsl);
    // A mixed-unit range is one the row UI cannot hold: it stays raw by design.
    if (dsl === "size:100M..4G") {
      assert.equal(r.advanced, true);
      continue;
    }
    assert.equal(r.advanced, false, dsl);
    // Normal form: the codec drops a redundant `=` (size:=0 -> size:0), so a
    // vector must be a fixed point after one pass.
    const once = conditionsToDsl(r.rows);
    assert.equal(conditionsToDsl(dslToRows(once).rows), once, dsl);
    if (!dsl.includes(":=")) assert.equal(once, dsl, dsl);
  }
  for (const dsl of NEW_VECTORS) {
    const r = dslToRows(dsl);
    assert.equal(r.advanced, false, dsl);
    assert.equal(conditionsToDsl(r.rows), dsl, dsl);
  }
});

test("M17: save-as-report columns are the previewed columns (minus item_id), with a fallback", () => {
  assert.deepEqual(
    reportColumnsFromPreview(["filename", "library", "item_id", "size", "size"]),
    ["filename", "library", "size"],
  );
  assert.deepEqual(reportColumnsFromPreview(null), ["rel_path", "library", "size"]);
  assert.deepEqual(reportColumnsFromPreview([]), ["rel_path", "library", "size"]);
});

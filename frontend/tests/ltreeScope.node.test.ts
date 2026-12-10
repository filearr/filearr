// M10: the LLM key's path_scope is an ltree in the scanner's encoding
// (rbac.path_to_ltree). The picker turns a folder under a library root into
// that scope; vectors below were produced by the backend encoder.

import assert from "node:assert/strict";
import { test } from "node:test";

import { encodeLabel, isLtree, libraryLabel, relFromPicked, scopeFor } from "../src/lib/ltreeScope.ts";

const LIB = "0190f2c3-4d5e-7abc-8def-1234567890ab";

test("library label is lib_<uuid hex>", () => {
  assert.equal(libraryLabel(LIB), "lib_0190f2c34d5e7abc8def1234567890ab");
  assert.equal(libraryLabel("0190F2C34D5E7ABC8DEF1234567890AB"), "lib_0190f2c34d5e7abc8def1234567890ab");
  assert.equal(libraryLabel("not-a-uuid"), null);
});

test("labels match the backend encoder (passthrough a-z0-9, _xx per UTF-8 byte)", () => {
  assert.equal(encodeLabel("movies"), "movies");
  assert.equal(encodeLabel("Movies"), "_4dovies");
  assert.equal(encodeLabel("Sci-Fi"), "_53ci_2d_46i");
  assert.equal(encodeLabel("a b"), "a_20b");
  assert.equal(encodeLabel("ü_x.mkv"), "_c3_bc_5fx_2emkv");
  assert.equal(encodeLabel("日本"), "_e6_97_a5_e6_9c_ac");
  assert.equal(encodeLabel(""), "_");
});

test("over-long labels (backend hashes them) are refused, not guessed", () => {
  assert.equal(encodeLabel("a".repeat(200)), "a".repeat(200));
  assert.equal(encodeLabel("a".repeat(201)), null);
  assert.equal(encodeLabel("A".repeat(66))?.length, 198);
  assert.equal(encodeLabel("A".repeat(67)), null);
});

test("scopeFor: library root is the library label; subfolders append", () => {
  assert.deepEqual(scopeFor(LIB, ""), { scope: "lib_0190f2c34d5e7abc8def1234567890ab" });
  assert.deepEqual(scopeFor(LIB, "/Movies/Sci-Fi/"), {
    scope: "lib_0190f2c34d5e7abc8def1234567890ab._4dovies._53ci_2d_46i",
  });
  assert.ok(scopeFor(LIB, "x/" + "a".repeat(201)).error);
  assert.ok(scopeFor("bad", "x").error);
});

test("relFromPicked: inside the root → relative path; outside → null", () => {
  assert.equal(relFromPicked("/data/media", "/data/media"), "");
  assert.equal(relFromPicked("/data/media/", "/data/media/movies"), "movies");
  assert.equal(relFromPicked("/data/media", "/data/media/movies/x"), "movies/x");
  assert.equal(relFromPicked("/data/media", "/data/mediax/movies"), null);
  assert.equal(relFromPicked("/data/media", "/other"), null);
});

test("isLtree: dotted labels of [A-Za-z0-9_-]", () => {
  assert.equal(isLtree("lib_ab.movies"), true);
  assert.equal(isLtree("a-b"), true);
  assert.equal(isLtree("a..b"), false);
  assert.equal(isLtree(".a"), false);
  assert.equal(isLtree("/data"), false);
  assert.equal(isLtree(""), false);
});

import { HASHED_SEGMENT, decodeLabel, decodeScope } from "../src/lib/ltreeScope.ts";

test("decodeLabel inverts encodeLabel", () => {
  for (const s of ["movies", "Movies", "Sci-Fi", "a b", "ü_x.mkv", "日本", ""]) {
    assert.equal(decodeLabel(encodeLabel(s)!), s, s);
  }
  assert.equal(decodeLabel("h__0123456789abcdef"), HASHED_SEGMENT);
});

test("decodeScope splits library and folder path", () => {
  assert.deepEqual(decodeScope("lib_0190f2c34d5e7abc8def1234567890ab"), {
    libraryHex: "0190f2c34d5e7abc8def1234567890ab",
    relPath: "",
  });
  assert.deepEqual(decodeScope("lib_0190f2c34d5e7abc8def1234567890ab.tv._53ci_2d_46i"), {
    libraryHex: "0190f2c34d5e7abc8def1234567890ab",
    relPath: "tv/Sci-Fi",
  });
  assert.equal(decodeScope("garbage.x"), null);
});

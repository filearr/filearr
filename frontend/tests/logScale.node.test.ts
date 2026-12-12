// logScale.ts: the Search size slider's log scale (A37). The slider moves in
// positions 0..SLIDER_STEPS; the search still gets exact byte bounds, rounded to
// the unit fmtBytes shows (one decimal), with the two ends exact.

import assert from "node:assert/strict";
import { test } from "node:test";

import { SLIDER_STEPS, fromSlider, roundToUnit, toSlider } from "../src/lib/logScale.ts";
import { fmtBytes } from "../src/lib/format.ts";

const KB = 1024;
const MB = KB * 1024;
const GB = MB * 1024;

test("the ends are exact, including min = 0", () => {
  for (const [min, max] of [[0, 100 * GB], [1, 5], [512, 3 * GB], [0, 1]]) {
    assert.equal(fromSlider(0, min, max), min);
    assert.equal(fromSlider(SLIDER_STEPS, min, max), max);
    assert.equal(toSlider(min, min, max), 0);
    assert.equal(toSlider(max, min, max), SLIDER_STEPS);
  }
});

test("out-of-range input clamps", () => {
  assert.equal(fromSlider(-5, 0, GB), 0);
  assert.equal(fromSlider(SLIDER_STEPS + 9, 0, GB), GB);
  assert.equal(toSlider(-1, 0, GB), 0);
  assert.equal(toSlider(2 * GB, 0, GB), SLIDER_STEPS);
  assert.equal(fromSlider(Number.NaN, 7, 9), 7);
});

test("a degenerate range (min = max) is position 0 and the one value", () => {
  assert.equal(toSlider(5, 5, 5), 0);
  assert.equal(fromSlider(500, 5, 5), 5);
});

test("the slider reaches both 1 KB and 100 GB on a 0..100 GB range", () => {
  const max = 100 * GB;
  const labels = new Set<string>();
  for (let p = 0; p <= SLIDER_STEPS; p++) labels.add(fmtBytes(fromSlider(p, 0, max)));
  assert.ok(labels.has("1 KB"), "1 KB reachable");
  assert.ok(labels.has("100 GB"), "100 GB reachable");
  // and 1 KB sits about a quarter of the way along, not in the first pixel
  const at1k = toSlider(KB, 0, max);
  assert.ok(at1k > 200 && at1k < 350, `1 KB at ${at1k}`);
});

test("fromSlider is monotonic (never decreases) across the track", () => {
  for (const [min, max] of [[0, 100 * GB], [0, 10], [3, 7 * MB], [4 * KB, 4 * KB + 3]]) {
    let prev = -1;
    for (let p = 0; p <= SLIDER_STEPS; p++) {
      const v = fromSlider(p, min, max);
      assert.ok(v >= prev, `${min}..${max} at ${p}: ${v} < ${prev}`);
      assert.ok(v >= min && v <= max, `${v} outside ${min}..${max}`);
      prev = v;
    }
  }
});

test("toSlider is monotonic and round-trips through fromSlider", () => {
  const min = 0;
  const max = 100 * GB;
  let prev = -1;
  for (let p = 0; p <= SLIDER_STEPS; p++) {
    const v = fromSlider(p, min, max);
    const back = toSlider(v, min, max);
    // Round trip: the position a value maps back to gives that same value.
    assert.equal(fromSlider(back, min, max), v, `p=${p} -> ${v} -> ${back}`);
    // (Neighbouring positions can share a value: whole bytes below 1 KB and the
    // one-decimal unit rounding above are coarser than a step near each unit's
    // low end, so the position itself need not come back.)
    assert.ok(back >= prev, "toSlider monotonic");
    prev = back;
  }
  for (const b of [1, 1000, KB, 1.5 * MB, 700 * MB, 3 * GB, 99 * GB]) {
    const v = fromSlider(toSlider(b, min, max), min, max);
    assert.ok(Math.abs(v - b) / b < 0.05, `${b} -> ${v}`);
  }
});

test("values come out as whole bytes rounded to the displayed unit", () => {
  assert.equal(roundToUnit(0), 0);
  assert.equal(roundToUnit(1023.4), 1023);
  assert.equal(roundToUnit(1536 + 30), 1536); // 1.5 KB
  assert.equal(roundToUnit(1.04 * MB), MB); // 1.0 MB
  assert.equal(roundToUnit(1.26 * GB), Math.round(1.3 * GB));
  for (let p = 0; p <= SLIDER_STEPS; p += 7) {
    const v = fromSlider(p, 0, 100 * GB);
    assert.ok(Number.isInteger(v), `${v} is whole bytes`);
    assert.equal(fmtBytes(v), fmtBytes(roundToUnit(v)));
  }
});

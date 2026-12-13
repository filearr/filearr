// Ruling 8 (P9 task 8): every colour comes from a token defined in app.css, and
// no text is smaller than text-2xs (11 px). This walks src/**/*.{svelte,ts}
// and fails on any raw Tailwind palette utility (with or without variant
// prefixes such as `dark:` / `hover:`) and on arbitrary pixel text sizes.
// app.css is where the raw values live, so it is not walked (the glob does not
// match .css anyway). P10 task 8 adds `ring-offset-<hue>` and arbitrary colour
// values (`bg-[#0f172a]`, `text-[rgb(…)]`, `border-[color-mix(…)]`, …).

import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

const SRC = fileURLToPath(new URL("../src", import.meta.url));

const PROPS =
  "bg|text|border|ring-offset|ring|divide|from|via|to|outline|fill|stroke|placeholder|accent|caret|decoration|shadow";
const HUES =
  "slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose|white|black";
// Leading boundary: start, whitespace, quote, backtick, `:` (variant prefix),
// `{`/`(`, `!` (important). Border/ring sides (`border-t-`, `border-x-`) count.
const PALETTE = new RegExp(
  String.raw`(?:^|[\s"'\x60:{(!])(?:${PROPS})(?:-[trblxyse])?-(?:${HUES})(?:-\d+)?(?:\/\d+)?(?![\w-])`,
  "g",
);
const ARBITRARY = new RegExp(
  String.raw`(?:^|[\s"'\x60:{(!])(?:${PROPS})(?:-[trblxyse])?-\[(?:#|(?:rgba?|hsla?|oklch|color-mix)\()[^\]\s]*\]`,
  "g",
);
const PX_TEXT = /text-\[\d+px\]/g;

function walk(dir: string, out: string[] = []): string[] {
  for (const e of readdirSync(dir, { withFileTypes: true })) {
    const p = join(dir, e.name);
    if (e.isDirectory()) walk(p, out);
    else if (/\.(svelte|ts)$/.test(e.name) && !/\.test\.ts$/.test(e.name)) out.push(p);
  }
  return out;
}

function offenders(re: RegExp): string[] {
  const hits: string[] = [];
  for (const f of walk(SRC)) {
    const lines = readFileSync(f, "utf8").split("\n");
    lines.forEach((line, i) => {
      const m = line.match(re);
      if (m) hits.push(`src/${relative(SRC, f)}:${i + 1}: ${m.map((s) => s.trim()).join(" ")}`);
    });
  }
  return hits;
}

test("the arbitrary-colour matcher catches what it should and nothing else", () => {
  const hit = (s: string) =>
    (s.match(ARBITRARY) ?? []).map((x) => x.trim().replace(/^[:"'{(!]/, ""));
  assert.deepEqual(hit('class="bg-[#0f172a] dark:text-[#fff]"'), ["bg-[#0f172a]", "text-[#fff]"]);
  assert.deepEqual(hit("hover:border-[rgb(1,2,3)] ring-[rgba(0,0,0,0.5)]"), [
    "border-[rgb(1,2,3)]",
    "ring-[rgba(0,0,0,0.5)]",
  ]);
  assert.deepEqual(hit("fill-[hsl(10_20%_30%)] stroke-[hsla(1,2%,3%,.5)]"), [
    "fill-[hsl(10_20%_30%)]",
    "stroke-[hsla(1,2%,3%,.5)]",
  ]);
  assert.deepEqual(hit("shadow-[oklch(0.5_0.1_200)] from-[color-mix(in_srgb,red,blue)]"), [
    "shadow-[oklch(0.5_0.1_200)]",
    "from-[color-mix(in_srgb,red,blue)]",
  ]);
  assert.deepEqual(hit("!outline-[#123] decoration-[#abc] caret-[#000] placeholder-[#111]"), [
    "outline-[#123]",
    "decoration-[#abc]",
    "caret-[#000]",
    "placeholder-[#111]",
  ]);
  assert.deepEqual(hit("via-[#000] to-[#fff] accent-[#f00] divide-[#0f0]"), [
    "via-[#000]",
    "to-[#fff]",
    "accent-[#f00]",
    "divide-[#0f0]",
  ]);
  // Token references, sizes and grid templates are not colours.
  assert.deepEqual(
    hit("bg-[var(--surface-2)] text-[13px] max-h-[60vh] grid-cols-[1fr_auto] w-[calc(100%-2rem)]"),
    [],
  );
  assert.deepEqual(hit("text-[length:var(--x)] border-[1.5px] shadow-[0_1px_2px_var(--shadow)]"), []);
});

test("the matcher catches what it should and nothing else", () => {
  const hit = (s: string) => (s.match(PALETTE) ?? []).map((x) => x.trim().replace(/^[:"'{(!]/, ""));
  assert.deepEqual(hit('class="text-slate-600 dark:text-slate-400"'), ["text-slate-600", "text-slate-400"]);
  assert.deepEqual(hit("hover:bg-black/50 border-t-red-500"), ["bg-black/50", "border-t-red-500"]);
  assert.deepEqual(hit("bg-white text-white"), ["bg-white", "text-white"]);
  assert.deepEqual(hit("text-muted bg-surface-3 border-border-strong text-warn bg-backdrop"), []);
  assert.deepEqual(hit("to-do from-scratch text-wrap"), []);
  assert.deepEqual(hit("ring-offset-white focus-visible:ring-offset-slate-900"), [
    "ring-offset-white",
    "ring-offset-slate-900",
  ]);
  assert.deepEqual(hit("ring-offset-2 ring-offset-surface ring-offset-bg"), []);
});

test("no raw palette utilities in src (colours come from app.css tokens)", () => {
  const hits = offenders(PALETTE);
  assert.equal(hits.length, 0, `${hits.length} raw palette utilities:\n${hits.join("\n")}`);
});

test("no arbitrary colour values in src (colours come from app.css tokens)", () => {
  const hits = offenders(ARBITRARY);
  assert.equal(hits.length, 0, `${hits.length} arbitrary colour values:\n${hits.join("\n")}`);
});

// P9 checklist: a refresh is shown by the RefreshCue bar + aria-busy, never by
// dimming the content (a dimmed row drops muted text below 4.5:1).
const LOADING_DIM = /\b(?:loading|refreshing|busy)\s*\?\s*["']opacity-\d+/g;

test("the loading-dim matcher catches conditional dims only", () => {
  assert.equal("{loading ? 'opacity-60' : ''}".match(LOADING_DIM)?.length, 1);
  assert.equal('class={refreshing ? "opacity-50" : ""}'.match(LOADING_DIM)?.length, 1);
  assert.equal("disabled:opacity-60 {count === 0 ? 'opacity-40' : ''}".match(LOADING_DIM), null);
});

test("no opacity loading dims in src (use RefreshCue)", () => {
  const hits = offenders(LOADING_DIM);
  assert.equal(hits.length, 0, `${hits.length} loading dims:\n${hits.join("\n")}`);
});

test("no arbitrary pixel text sizes in src (smallest is text-2xs, 11 px)", () => {
  const hits = offenders(PX_TEXT);
  assert.equal(hits.length, 0, `${hits.length} text-[Npx] classes:\n${hits.join("\n")}`);
});

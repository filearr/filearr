// Ruling 8 (P9 task 8): every colour comes from a token defined in app.css, and
// no text is smaller than text-2xs (11 px). This walks src/**/*.{svelte,ts}
// and fails on any raw Tailwind palette utility (with or without variant
// prefixes such as `dark:` / `hover:`) and on arbitrary pixel text sizes.
// app.css is where the raw values live, so it is not walked (the glob does not
// match .css anyway).

import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

const SRC = fileURLToPath(new URL("../src", import.meta.url));

const PROPS =
  "bg|text|border|ring|divide|from|via|to|outline|fill|stroke|placeholder|accent|caret|decoration|shadow";
const HUES =
  "slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose|white|black";
// Leading boundary: start, whitespace, quote, backtick, `:` (variant prefix),
// `{`/`(`, `!` (important). Border/ring sides (`border-t-`, `border-x-`) count.
const PALETTE = new RegExp(
  String.raw`(?:^|[\s"'\x60:{(!])(?:${PROPS})(?:-[trblxyse])?-(?:${HUES})(?:-\d+)?(?:\/\d+)?(?![\w-])`,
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

test("the matcher catches what it should and nothing else", () => {
  const hit = (s: string) => (s.match(PALETTE) ?? []).map((x) => x.trim().replace(/^[:"'{(!]/, ""));
  assert.deepEqual(hit('class="text-slate-600 dark:text-slate-400"'), ["text-slate-600", "text-slate-400"]);
  assert.deepEqual(hit("hover:bg-black/50 border-t-red-500"), ["bg-black/50", "border-t-red-500"]);
  assert.deepEqual(hit("bg-white text-white"), ["bg-white", "text-white"]);
  assert.deepEqual(hit("text-muted bg-surface-3 border-border-strong text-warn bg-backdrop"), []);
  assert.deepEqual(hit("to-do from-scratch text-wrap"), []);
});

test("no raw palette utilities in src (colours come from app.css tokens)", () => {
  const hits = offenders(PALETTE);
  assert.equal(hits.length, 0, `${hits.length} raw palette utilities:\n${hits.join("\n")}`);
});

test("no arbitrary pixel text sizes in src (smallest is text-2xs, 11 px)", () => {
  const hits = offenders(PX_TEXT);
  assert.equal(hits.length, 0, `${hits.length} text-[Npx] classes:\n${hits.join("\n")}`);
});

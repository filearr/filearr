// Rules about the source itself, and the table's row keys.

import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { test } from "node:test";

import { rowKeys } from "../src/lib/ui/rowKeys.ts";

test("rows that share a key still get one each", () => {
  const id = (r: { id: string }) => r.id;
  assert.deepEqual(rowKeys([{ id: "a" }, { id: "b" }, { id: "a" }, { id: "a" }], id), ["a", "b", "a#1", "a#2"]);
  assert.deepEqual(rowKeys([], id), []);
});

test("a silenced accessibility warning says why", () => {
  const src = new URL("../src/", import.meta.url);
  const bare: string[] = [];
  for (const f of readdirSync(src, { recursive: true, encoding: "utf8" })) {
    if (!f.endsWith(".svelte")) continue;
    const lines = readFileSync(new URL(f.replaceAll("\\", "/"), src), "utf8").split("\n");
    lines.forEach((line, i) => {
      if (!/<!--\s*svelte-ignore a11y/.test(line)) return;
      let above = i - 1;
      while (/svelte-ignore/.test(lines[above] ?? "")) above -= 1;
      if (!/-->\s*$/.test(lines[above] ?? "")) bare.push(`${f}:${i + 1}`);
    });
  }
  assert.deepEqual(bare, [], "put a comment with the reason right above svelte-ignore");
});

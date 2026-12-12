// Theme resolution: Light / Dark / System → the theme actually painted, and the
// <meta name="theme-color"> value per painted theme. themeMode.ts is DOM-free.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { MODES, THEME_COLOR, isMode, resolveTheme, themeColor } from "../src/lib/themeMode.ts";

test("resolveTheme: an explicit mode ignores the OS", () => {
  assert.equal(resolveTheme("light", true), "light");
  assert.equal(resolveTheme("light", false), "light");
  assert.equal(resolveTheme("dark", true), "dark");
  assert.equal(resolveTheme("dark", false), "dark");
});

test("resolveTheme: system follows the OS preference", () => {
  assert.equal(resolveTheme("system", true), "dark");
  assert.equal(resolveTheme("system", false), "light");
});

test("isMode accepts exactly the three modes", () => {
  assert.deepEqual([...MODES], ["light", "dark", "system"]);
  for (const m of MODES) assert.equal(isMode(m), true);
  for (const bad of [null, undefined, "", "Dark", "auto", 1, {}]) assert.equal(isMode(bad), false);
});

test("themeColor is the painted theme's --surface", () => {
  assert.equal(themeColor("light"), THEME_COLOR.light);
  assert.equal(themeColor("dark"), THEME_COLOR.dark);
  // Kept in step with app.css: the first --surface is :root (light), the
  // second the .dark override.
  const css = readFileSync(new URL("../src/app.css", import.meta.url), "utf8");
  const surfaces = [...css.matchAll(/--surface:\s*(#[0-9a-fA-F]{6})/g)].map((m) => m[1].toLowerCase());
  assert.deepEqual(surfaces.slice(0, 2), [THEME_COLOR.light, THEME_COLOR.dark]);
});

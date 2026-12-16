// public/theme-boot.js (P10 ruling 9): a blocking classic script in <head>
// paints the right theme before CSS and the app load. It cannot import
// themeMode.ts (no modules, no bundling: it is served as-is), so this test runs
// it in a sandbox for every stored mode x OS preference and requires exactly
// what renderTheme() would paint: resolveTheme() and THEME_COLOR.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

import { MODES, THEME_COLOR, resolveTheme, type Mode } from "../src/lib/themeMode.ts";

const SRC = readFileSync(new URL("../public/theme-boot.js", import.meta.url), "utf8");
const INDEX = readFileSync(new URL("../index.html", import.meta.url), "utf8");

type Outcome = { dark: boolean; colorScheme: string; metas: string[] };

function run(stored: string | null | "throw", osDark: boolean | "nomatch"): Outcome {
  const classes = new Set<string>();
  const style: Record<string, string> = {};
  const metas = [{ content: "#000000" }, { content: "#000000" }].map((m) => ({
    setAttribute: (k: string, v: string) => {
      if (k === "content") m.content = v;
    },
    m,
  }));
  const sandbox = {
    localStorage: {
      getItem: (k: string) => {
        if (stored === "throw") throw new Error("SecurityError");
        return k === "theme" ? stored : null;
      },
    },
    matchMedia:
      osDark === "nomatch"
        ? undefined
        : (q: string) => ({ matches: q === "(prefers-color-scheme: dark)" && osDark }),
    document: {
      documentElement: {
        classList: {
          add: (c: string) => void classes.add(c),
          remove: (c: string) => void classes.delete(c),
          toggle: (c: string, on?: boolean) => {
            const want = on ?? !classes.has(c);
            if (want) classes.add(c);
            else classes.delete(c);
            return want;
          },
        },
        style,
      },
      querySelectorAll: (sel: string) => (sel === 'meta[name="theme-color"]' ? metas : []),
    },
  };
  // Browsers expose these on window as well as globally.
  (sandbox as Record<string, unknown>).window = sandbox;
  vm.runInNewContext(SRC, sandbox);
  return { dark: classes.has("dark"), colorScheme: style.colorScheme, metas: metas.map((x) => x.m.content) };
}

test("theme-boot.js matches resolveTheme for every stored mode x OS preference", () => {
  for (const mode of MODES) {
    for (const os of [true, false]) {
      const want = resolveTheme(mode as Mode, os);
      const got = run(mode, os);
      assert.deepEqual(
        got,
        { dark: want === "dark", colorScheme: want, metas: [THEME_COLOR[want], THEME_COLOR[want]] },
        `${mode} / os ${os ? "dark" : "light"}`,
      );
    }
  }
});

test("theme-boot.js: missing, unknown or unreadable storage means System (as theme.svelte.ts)", () => {
  for (const stored of [null, "", "Dark", "auto", "throw"] as const) {
    for (const os of [true, false]) {
      const want = resolveTheme("system", os);
      assert.deepEqual(
        run(stored, os),
        { dark: want === "dark", colorScheme: want, metas: [THEME_COLOR[want], THEME_COLOR[want]] },
        `${stored} / ${os}`,
      );
    }
  }
});

test("theme-boot.js: no matchMedia -> light under System, never throws", () => {
  assert.deepEqual(run("system", "nomatch"), { dark: false, colorScheme: "light", metas: ["#ffffff", "#ffffff"] });
  assert.deepEqual(run("dark", "nomatch").dark, true);
});

test("theme-boot.js is a plain ES5 classic script (no modules, arrows or block bindings)", () => {
  assert.doesNotThrow(() => new vm.Script(SRC));
  const code = SRC.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "");
  for (const re of [/\bimport\b/, /\bexport\b/, /=>/, /\blet\b/, /\bconst\b/, /`/, /\bclass\b/]) {
    assert.doesNotMatch(code, re, String(re));
  }
});

test("index.html: theme-boot.js is a blocking external script before any stylesheet; no inline script", () => {
  const boot = INDEX.indexOf('<script src="/theme-boot.js"></script>');
  assert.ok(boot > 0 && boot < INDEX.indexOf("</head>"));
  const css = INDEX.search(/<link[^>]+rel="stylesheet"/);
  assert.ok(css === -1 || boot < css);
  for (const m of INDEX.matchAll(/<script\b([^>]*)>/gi)) assert.match(m[1], /\bsrc=/, `inline script: ${m[0]}`);
});

test("index.html: color-scheme meta and paired theme-color metas use the --surface values", () => {
  assert.match(INDEX, /<meta name="color-scheme" content="light dark"\s*\/?>/);
  const metas = [...INDEX.matchAll(/<meta name="theme-color" content="(#[0-9a-f]{6})" media="\(prefers-color-scheme: (light|dark)\)"\s*\/?>/g)];
  assert.deepEqual(
    metas.map((m) => [m[2], m[1]]),
    [
      ["light", THEME_COLOR.light],
      ["dark", THEME_COLOR.dark],
    ],
  );
});

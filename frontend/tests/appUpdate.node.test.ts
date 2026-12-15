// What an open tab does around an update, and what it remembers of its errors.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { mayReload } from "../src/lib/chunkReload.ts";
import { sharedOnce } from "../src/lib/configCache.ts";
import { describeError, loggedErrors, logError } from "../src/lib/errorLog.ts";
import { THEME_COLOR, resolveTheme } from "../src/lib/themeMode.ts";

test("a missing chunk reloads the page once, not in a loop", () => {
  const now = 1_000_000_000;
  assert.equal(mayReload(null, now), true);
  assert.equal(mayReload(String(now - 5_000), now), false);
  assert.equal(mayReload(String(now - 61_000), now), true);
  assert.equal(mayReload("junk", now), true);
});

test("the error log keeps the latest twenty, shortened", () => {
  for (let i = 0; i < 25; i++) logError("#/jobs", new TypeError(`no ${i}`), new Date(0));
  const log = loggedErrors();
  assert.equal(log.length, 20);
  assert.deepEqual(log.at(-1), { at: "1970-01-01T00:00:00.000Z", where: "#/jobs", message: "TypeError: no 24" });
  assert.equal(describeError("x".repeat(600)).length, 501);
});

test("a shared answer is fetched again once it is too old", async () => {
  let calls = 0;
  const get = sharedOnce(async () => ++calls, 20);
  assert.deepEqual(await Promise.all([get(), get()]), [1, 1]);
  await new Promise((r) => setTimeout(r, 30));
  assert.equal(await get(), 2);
});

// The script runs before any module, so it repeats the theme rule. Run it against
// every case and compare with the real one.
test("theme-init.js paints what theme.svelte.ts will paint", () => {
  const code = readFileSync(new URL("../public/theme-init.js", import.meta.url), "utf8");
  for (const stored of ["light", "dark", "system", "junk", null]) {
    for (const osDark of [true, false]) {
      let dark = false;
      let color: string = THEME_COLOR.light;
      new Function("localStorage", "window", "document", code)(
        { getItem: () => stored },
        { matchMedia: () => ({ matches: osDark }) },
        {
          documentElement: { classList: { add: () => (dark = true) } },
          querySelector: () => ({ setAttribute: (_: string, v: string) => (color = v) }),
        },
      );
      const mode = stored === "light" || stored === "dark" ? stored : "system";
      const want = resolveTheme(mode, osDark);
      assert.equal(dark, want === "dark", `${stored} / os dark ${osDark}`);
      assert.equal(color, THEME_COLOR[want]);
    }
  }
});

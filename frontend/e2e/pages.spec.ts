// Every page at phone and desktop width in both themes: it renders, nothing fails
// behind it, axe finds nothing, it does not jump while loading or scroll sideways.
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";

import { expect, test, type Page } from "@playwright/test";

import { SUBROUTES } from "../src/lib/routes.ts";

const axe = readFileSync(createRequire(import.meta.url).resolve("axe-core/axe.min.js"), "utf8");
const CLS_LIMIT = 0.1;

const ROUTES = [
  "search", "search?q=photo", "libraries", "health", "alerts", "timeline", "reports", "taxonomy",
  "filter-builder", "help", "about", "account",
  ...Object.entries(SUBROUTES).flatMap(([page, subs]) => subs.map((sub) => `${page}/${sub}`)),
];

function watch(page: Page): string[] {
  const problems: string[] = [];
  page.on("pageerror", (e) => problems.push(`uncaught: ${e.message}`));
  page.on("console", (m) => {
    // A failed request is reported below, with its address.
    if (m.type() === "error" && !m.text().startsWith("Failed to load resource")) {
      problems.push(`console: ${m.text()}`);
    }
  });
  page.on("response", (r) => {
    // No thumbnail for a file that has none is an answer, not a failure.
    if (r.status() >= 400 && !r.url().includes("/thumb?")) {
      problems.push(`${r.status()} ${new URL(r.url()).pathname}`);
    }
  });
  return problems;
}

/** Largest burst of layout shift (the web-vitals definition), from the start. */
async function recordShifts(page: Page) {
  await page.addInitScript(() => {
    const w = window as unknown as { __cls: number };
    w.__cls = 0;
    let sum = 0, first = 0, last = 0;
    new PerformanceObserver((list) => {
      for (const e of list.getEntries() as unknown as
        { value: number; hadRecentInput: boolean; startTime: number }[]) {
        if (e.hadRecentInput) continue;
        if (e.startTime - last > 1000 || e.startTime - first > 5000) {
          sum = 0;
          first = e.startTime;
        }
        last = e.startTime;
        sum += e.value;
        w.__cls = Math.max(w.__cls, sum);
      }
    }).observe({ type: "layout-shift", buffered: true });
  });
}

// Which of the two answers comes first depends on the machine.
for (const slow of ["**/system/jobs/summary", "**/system/backups"]) {
  test(`backups do not jump when ${slow} is slow`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    let held = 0;
    await page.route(slow, async (route) => {
      held += 1;
      await new Promise((r) => setTimeout(r, 800));
      await route.continue();
    });
    await recordShifts(page);
    await page.goto("/#/jobs/backups");
    await page.getByRole("button", { name: "Back up now" }).waitFor();
    await page.waitForTimeout(1500);
    expect(held).toBeGreaterThan(0);
    const cls = await page.evaluate(() => (window as unknown as { __cls: number }).__cls);
    expect(cls, "layout shift").toBeLessThan(0.05); // it was 0.07 to 0.11
  });
}

for (const [width, height] of [[390, 844], [1280, 900]]) {
  for (const colorScheme of ["light", "dark"] as const) {
    test.describe(`${width}px ${colorScheme}`, () => {
      test.use({ viewport: { width, height }, colorScheme });
      for (const route of ROUTES) {
        test(route, async ({ page }) => {
          const problems = watch(page);
          await recordShifts(page);
          await page.goto(`/#/${route}`);
          await page.getByRole("main").waitFor();
          await page.waitForTimeout(1500); // pages that poll are never idle

          expect.soft(problems).toEqual([]);
          const cls = await page.evaluate(() => (window as unknown as { __cls: number }).__cls);
          expect.soft(cls, "layout shift").toBeLessThan(CLS_LIMIT);
          const wide = await page.evaluate(
            () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
          );
          expect.soft(wide, "sideways overflow in px").toBeLessThanOrEqual(0);

          await page.evaluate(axe);
          const violations = await page.evaluate(async () => {
            const { axe } = window as unknown as { axe: typeof import("axe-core") };
            const r = await axe.run(document, { resultTypes: ["violations"] });
            return r.violations.flatMap((v) =>
              v.nodes.slice(0, 3).map((n) => `${v.id} ${n.target.join(" ")}: ${n.html.slice(0, 120)}`),
            );
          });
          expect.soft(violations, "axe").toEqual([]);
        });
      }
    });
  }
}

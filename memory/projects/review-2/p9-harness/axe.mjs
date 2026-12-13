// Task 8 axe colour-contrast sweep. Same targets and opened states as
// sweep.mjs (every route and sub from frontend/src/lib/routes.ts; phone Menu,
// account menu, per-route EXTRA states), in a light and a dark colorScheme
// context. Runs axe-core's `color-contrast` rule only, after each state.
// axe-core is not a repo dependency: fetch it outside the repo (e.g.
// `npm pack axe-core@4.10.2` in a scratch dir) and pass the path to axe.min.js.
// usage: node --experimental-strip-types axe.mjs <baseUrl> <out.json> <axe.min.js> [width] [route,route…]
import fs from "node:fs";
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const [base, outFile, axePath, width, only] = process.argv.slice(2);
const routesTs = process.env.ROUTES_TS ?? "/home/user/filearr/frontend/src/lib/routes.ts";
const src = fs.readFileSync(routesTs, "utf8");
const labels = src.match(/const PAGE_LABELS[^{]*\{([\s\S]*?)\n\};/)[1];
const pages = [...labels.matchAll(/^\s*"?([a-z-]+)"?:/gm)].map((m) => m[1]);
const { SUBROUTES } = await import(routesTs);
const targets = [];
for (const p of pages) {
  if (SUBROUTES[p]) for (const s of SUBROUTES[p]) targets.push(`${p}/${s}`);
  else if (p === "browse") targets.push(process.env.BROWSE ?? "browse/lib1/");
  else targets.push(p);
}
if (only) targets.splice(0, targets.length, ...targets.filter((t) => only.split(",").includes(t)));
const W = Number(width ?? 1280);
const H = W < 600 ? 740 : 900;
// Runs in the page: axe color-contrast only; returns node targets + data.
// AXE_RULES=all (Task 11) runs every rule axe enables by default; otherwise
// color-contrast only, as in Task 8.
const allRules = process.env.AXE_RULES === "all";
const runAxe = async (all) => {
  const r = await window.axe.run(document, all ? { resultTypes: ["violations"] } : { runOnly: { type: "rule", values: ["color-contrast"] }, resultTypes: ["violations"] });
  const nodes = [];
  for (const v of r.violations) for (const n of v.nodes) {
    const d = n.any?.[0]?.data ?? {};
    nodes.push({ rule: v.id, impact: v.impact, target: n.target.join(" "), html: n.html.slice(0, 140), fg: d.fgColor, bg: d.bgColor, ratio: d.contrastRatio, need: d.expectedContrastRatio, size: d.fontSize });
  }
  return nodes;
};
const probe = async (page) => {
  // P10: the app now sends an enforcing CSP (script-src 'self'), which blocks
  // addScriptTag's inline <script>. Evaluate the source through the protocol
  // instead (not subject to the page's CSP), so the page keeps its real policy.
  if (!(await page.evaluate(() => !!window.axe))) await page.evaluate(fs.readFileSync(axePath, "utf8"));
  return page.evaluate(runAxe, allRules);
};
const click = (role, name) => async (p) => { await p.getByRole(role, { name, exact: true }).first().click({ timeout: 2000 }); };
const EXTRA = {
  search: [
    ["saved", click("button", "Saved ▾")],
    ["filters", click("button", "Filters ▾")],
    ["principal", async (p) => { await p.getByLabel("Readable by principal").click({ timeout: 2000 }); await p.locator("#principal-suggestions").waitFor({ timeout: 2000 }); }],
    ["principal-closed", async (p) => { await p.keyboard.press("Escape"); await p.locator("body").click({ position: { x: 5, y: 5 } }); await p.locator("#principal-suggestions").waitFor({ state: "detached", timeout: 2000 }); }],
    ["tag-suggest", async (p) => { const i = p.getByLabel("Add tag filter"); await i.click({ timeout: 2000 }); await i.fill("hol"); await p.locator("#tag-suggestions").waitFor({ timeout: 2000 }); }],
    ["tag-closed", async (p) => { await p.getByLabel("Add tag filter").fill(""); await p.keyboard.press("Escape"); await p.locator("body").click({ position: { x: 5, y: 5 } }); }],
    ["results", async (p) => { await p.getByLabel("Search your library").fill("photo"); await p.keyboard.press("Enter"); await p.locator("#search-results").waitFor({ timeout: 3000 }); }],
    ["grid", click("button", "Grid")],
    ["select", async (p) => { await p.locator("#search-results input[type=checkbox]").first().click({ timeout: 2000, force: true }); await p.getByRole("region", { name: "Bulk edit selected items" }).or(p.locator('[aria-label="Bulk edit selected items"]')).first().waitFor({ timeout: 2000 }); }],
    ["map", click("button", "Map")],
    ["list", click("button", "List")],
  ],
  "filter-builder": [["raw", async (p) => { await p.getByRole("button", { name: /raw/i }).first().click({ timeout: 2000 }); }]],
  reports: [["download", async (p) => { await p.getByRole("button", { name: /Download/ }).first().click({ timeout: 2000 }); }]],
};
const browser = await chromium.launch();
const results = [];
for (const theme of ["light", "dark"]) {
  const ctx = await browser.newContext({ viewport: { width: W, height: H }, colorScheme: theme, serviceWorkers: "block", ...(process.env.STORAGE_STATE ? { storageState: process.env.STORAGE_STATE } : {}), reducedMotion: "reduce" });
  await ctx.addInitScript((t) => { try { localStorage.setItem("filearr.theme", t); } catch {} }, theme);
  const page = await ctx.newPage();
  for (const t of targets) {
    await page.goto(`${base}/#/${t}`);
    await page.waitForLoadState("networkidle").catch(() => {});
    await page.waitForTimeout(400);
    const dark = await page.evaluate(() => document.documentElement.classList.contains("dark"));
    const checks = [["page", await probe(page)]];
    const menu = page.getByRole("button", { name: "Menu", exact: true });
    if (await menu.isVisible().catch(() => false)) {
      await menu.click(); await page.waitForTimeout(200);
      checks.push(["menu", await probe(page)]);
      await page.keyboard.press("Escape"); await page.waitForTimeout(100);
    }
    const acct = page.locator("header [aria-haspopup]").last();
    if (await acct.isVisible().catch(() => false)) {
      await acct.click(); await page.waitForTimeout(250);
      checks.push(["account", await probe(page)]);
      await page.keyboard.press("Escape"); await page.waitForTimeout(100);
    }
    for (const [k, fn] of EXTRA[t] ?? []) {
      try { await fn(page); await page.waitForTimeout(400); checks.push([k, await probe(page)]); }
      catch { checks.push([k + "-skip", []]); }
    }
    // A node failing in several states counts once per route × theme.
    const uniq = new Map();
    for (const [k, nodes] of checks) for (const n of nodes) if (!uniq.has(n.rule + " " + n.target)) uniq.set(n.rule + " " + n.target, { ...n, state: k });
    const title = await page.title();
    results.push({ route: t, theme, title, darkClass: dark, nodes: uniq.size, states: checks.map(([k, n]) => `${k}:${n.length}`), list: [...uniq.values()] });
    console.log(`${uniq.size ? "FAIL" : "pass"} ${theme.padEnd(5)} ${t.padEnd(22)} ${uniq.size} [${title}] ${checks.map(([k, n]) => `${k}:${n.length}`).join(" ")}`);
    for (const n of [...uniq.values()].slice(0, 6)) console.log(`     ${n.state}: ${n.rule} ${n.target} ${n.rule === "color-contrast" ? `${n.fg} on ${n.bg} ${n.ratio}` : n.html.slice(0, 80)}`);
  }
  await ctx.close();
}
await browser.close();
fs.writeFileSync(outFile, JSON.stringify(results, null, 2));

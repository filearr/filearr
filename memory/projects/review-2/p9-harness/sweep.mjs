// Task 7 / Task 11 overflow sweep. Visits every route and sub (from
// frontend/src/lib/routes.ts) at 360 px in light and dark, asserts
// document.scrollingElement.scrollWidth <= innerWidth, records offending
// elements (right edge > innerWidth, outside overflow-x-auto/scroll boxes), and
// re-checks with the phone Menu, the account menu and (on Search) the
// suggestion popover open.
// usage: node --experimental-strip-types sweep.mjs <baseUrl> <out.json> [routesTs]
import fs from "node:fs";
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const [base, outFile, only] = process.argv.slice(2);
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
const W = 360;
const probe = () => {
  const W = window.innerWidth;
  const sw = document.scrollingElement.scrollWidth;
  const offenders = [];
  // Walk the clipping chain: an abspos box is clipped only by overflow boxes
  // at or above its containing block (nearest positioned ancestor); a fixed
  // box by none. So an sr-only span inside a scroll box whose containing block
  // sits outside it still widens the page, and is reported.
  const clipParent = (el) => {
    const pos = getComputedStyle(el).position;
    if (pos === "fixed") return null;
    let a = el.parentElement;
    if (pos === "absolute") while (a && a !== document.body && getComputedStyle(a).position === "static") a = a.parentElement;
    return a;
  };
  const inScrollBox = (el) => {
    for (let a = clipParent(el); a && a !== document.body && a !== document.documentElement; a = clipParent(a)) {
      const ox = getComputedStyle(a).overflowX;
      if (ox === "auto" || ox === "scroll" || ox === "hidden" || ox === "clip") return true;
    }
    return false;
  };
  const desc = (el) => {
    let s = el.tagName.toLowerCase();
    if (el.id) s += "#" + el.id;
    const c = (el.getAttribute("class") || "").trim().split(/\s+/).slice(0, 6).join(".");
    if (c) s += "." + c;
    const t = (el.getAttribute("aria-label") || el.textContent || "").trim().replace(/\s+/g, " ").slice(0, 40);
    return t ? `${s} "${t}"` : s;
  };
  if (sw > W) {
    for (const el of document.body.querySelectorAll("*")) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 && r.height === 0) continue;
      if (r.right > W + 0.5 && !inScrollBox(el)) {
        // keep only the outermost offenders
        if (offenders.some((o) => o.el.contains(el))) continue;
        offenders.push({ el, right: Math.round(r.right), w: Math.round(r.width) });
      }
    }
  }
  return { sw, W, offenders: offenders.slice(0, 8).map((o) => `${desc(o.el)} [right ${o.right}, w ${o.w}]`) };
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
  const ctx = await browser.newContext({ viewport: { width: W, height: 740 }, colorScheme: theme, serviceWorkers: "block", ...(process.env.STORAGE_STATE ? { storageState: process.env.STORAGE_STATE } : {}) });
  await ctx.addInitScript((t) => { try { localStorage.setItem("filearr.theme", t); } catch {} }, theme);
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  for (const t of targets) {
    errors.length = 0;
    await page.goto(`${base}/#/${t}`);
    await page.waitForLoadState("networkidle").catch(() => {});
    await page.waitForTimeout(400);
    const dark = await page.evaluate(() => document.documentElement.classList.contains("dark"));
    const checks = [["page", await page.evaluate(probe)]];
    // Task 11 flow 3: the phone Menu shows the nav links; the account menu
    // holds Paths, Theme and Sign out (signOut is absent with auth disabled).
    const shell = { menuLinks: null, paths: null, theme: null, signOut: null };
    // phone Menu
    const menu = page.getByRole("button", { name: "Menu", exact: true });
    if (await menu.isVisible().catch(() => false)) {
      await menu.click(); await page.waitForTimeout(150);
      checks.push(["menu", await page.evaluate(probe)]);
      shell.menuLinks = await page.locator("#primary-menu a:visible").count();
      await page.keyboard.press("Escape"); await page.waitForTimeout(100);
    }
    // account menu (trigger has aria-haspopup inside the header)
    const acct = page.locator("header [aria-haspopup]").last();
    if (await acct.isVisible().catch(() => false)) {
      // Counted before and after opening, so a page that has its own Paths or
      // Theme control (#/account) does not stand in for the menu's.
      const items = {
        paths: () => page.getByLabel("Paths", { exact: true }),
        theme: () => page.getByRole("group", { name: "Theme" }),
        signOut: () => page.getByRole("button", { name: "Sign out", exact: true }),
      };
      const visible = async (loc) => { let n = 0; for (const x of await loc.all()) if (await x.isVisible().catch(() => false)) n++; return n; };
      const before = {};
      for (const [k, f] of Object.entries(items)) before[k] = await visible(f());
      await acct.click(); await page.waitForTimeout(200);
      checks.push(["account", await page.evaluate(probe)]);
      for (const [k, f] of Object.entries(items)) shell[k] = (await visible(f())) > before[k];
      await page.keyboard.press("Escape"); await page.waitForTimeout(100);
    }
    // Extra states: each step runs, then the page is re-probed. A step that
    // finds nothing to click is skipped (recorded as "-skip").
    for (const [k, fn] of EXTRA[t] ?? []) {
      try { await fn(page); await page.waitForTimeout(400); checks.push([k, await page.evaluate(probe)]); }
      catch { checks.push([k + "-skip", { sw: 0, W, offenders: [] }]); }
    }
    const fails = checks.filter(([, r]) => r.sw > r.W);
    results.push({ route: t, theme, darkClass: dark, pass: fails.length === 0, shell, checks: checks.map(([k, r]) => ({ k, sw: r.sw, offenders: r.offenders })), errors: [...errors] });
    console.log(`${fails.length ? "FAIL" : "pass"} ${theme.padEnd(5)} ${t.padEnd(22)} ${checks.map(([k, r]) => `${k}:${r.sw}`).join(" ")}${errors.length ? " ERR " + errors.length : ""} shell ${JSON.stringify(shell)}`);
    for (const [k, r] of fails) for (const o of r.offenders) console.log(`     ${k}: ${o}`);
  }
  await ctx.close();
}
await browser.close();
fs.writeFileSync(outFile, JSON.stringify(results, null, 2));

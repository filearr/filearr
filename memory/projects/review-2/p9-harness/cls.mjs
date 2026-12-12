// Task 9 CLS sweep. Cold-loads every route and sub (from
// frontend/src/lib/routes.ts) in a fresh context at 360x740, 768x1024 and
// 1280x800 (light theme; THEME=dark to repeat in dark), observes `layout-shift`
// entries (PerformanceObserver, buffered, ignoring hadRecentInput) and reports
// CLS as the largest session window (gap < 1 s, window <= 5 s). Waits for
// network idle + 1.5 s. Then, on Admin/Jobs/Agents, clicks each SubNav link
// from the first sub and measures the shifts after the click: `cls` is the
// standard score (input-adjacent shifts excluded), `raw` counts every shift.
// Run the mock with MOCK_DELAY=1 so async sections arrive late.
// usage: node --experimental-strip-types cls.mjs <baseUrl> <out.json> [route,route…]
import fs from "node:fs";
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const [base, outFile, only] = process.argv.slice(2);
const theme = process.env.THEME ?? "light";
const routesTs = process.env.ROUTES_TS ?? "/home/user/filearr/frontend/src/lib/routes.ts";
const src = fs.readFileSync(routesTs, "utf8");
const labels = src.match(/const PAGE_LABELS[^{]*\{([\s\S]*?)\n\};/)[1];
const pages = [...labels.matchAll(/^\s*"?([a-z-]+)"?:/gm)].map((m) => m[1]);
const { SUBROUTES, SUB_LABELS } = await import(routesTs);
const targets = [];
for (const p of pages) {
  if (SUBROUTES[p]) for (const s of SUBROUTES[p]) targets.push(`${p}/${s}`);
  else if (p === "browse") targets.push(process.env.BROWSE ?? "browse/lib1/");
  else targets.push(p);
}
// Task 11: Search with results (the default route shows none until a query).
targets.push(`search?q=${process.env.SEARCH_Q ?? "photo"}`);
const pick = (list) => (only ? list.filter((t) => only.split(",").some((o) => t === o || t.startsWith(o + "/"))) : list);
const SIZES = [[360, 740], [768, 1024], [1280, 800]];

// Installed before any page script: collects every layout-shift with its
// largest sources, so a report can name what moved.
const observe = () => {
  window.__ls = [];
  const desc = (n) => {
    if (!n || n.nodeType !== 1) return n ? "#text" : "?";
    let s = n.tagName.toLowerCase();
    if (n.id) s += "#" + n.id;
    const c = (n.getAttribute("class") || "").trim().split(/\s+/).slice(0, 4).join(".");
    if (c) s += "." + c;
    const t = (n.getAttribute("aria-label") || n.textContent || "").trim().replace(/\s+/g, " ").slice(0, 30);
    return t ? `${s} "${t}"` : s;
  };
  new PerformanceObserver((l) => {
    for (const e of l.getEntries())
      window.__ls.push({
        t: Math.round(e.startTime), v: e.value, input: e.hadRecentInput,
        src: (e.sources || []).map((s) => `${desc(s.node)} y${Math.round(s.previousRect.y)}→${Math.round(s.currentRect.y)} h${Math.round(s.previousRect.height)}→${Math.round(s.currentRect.height)}${Math.round(s.previousRect.x) !== Math.round(s.currentRect.x) || Math.round(s.previousRect.width) !== Math.round(s.currentRect.width) ? ` x${Math.round(s.previousRect.x)}→${Math.round(s.currentRect.x)} w${Math.round(s.previousRect.width)}→${Math.round(s.currentRect.width)}` : ""}`),
      });
  }).observe({ type: "layout-shift", buffered: true });
};
// Largest session window: shifts < 1 s apart, window capped at 5 s.
const sessionCls = (entries) => {
  let best = 0, cur = 0, first = -1, prev = -1, bestWin = [], win = [];
  for (const e of entries) {
    if (first >= 0 && (e.t - prev < 1000) && (e.t - first < 5000)) { cur += e.v; win.push(e); }
    else { cur = e.v; first = e.t; win = [e]; }
    prev = e.t;
    if (cur > best) { best = cur; bestWin = [...win]; }
  }
  return { cls: +best.toFixed(4), win: bestWin };
};
const settle = async (page) => {
  await page.waitForLoadState("networkidle", { timeout: 10000 }).catch(() => {});
  await page.waitForTimeout(1500);
};
const top = (win) => win.filter((e) => e.v >= 0.005).sort((a, b) => b.v - a.v).slice(0, 4).map((e) => `${e.v.toFixed(3)}@${e.t}: ${e.src.join(" | ")}`);

const browser = await chromium.launch();
const results = [];
const runWidth = async ([w, h]) => {
  const out = [];
  const fresh = async () => {
    const ctx = await browser.newContext({ viewport: { width: w, height: h }, colorScheme: theme, serviceWorkers: "block", ...(process.env.STORAGE_STATE ? { storageState: process.env.STORAGE_STATE } : {}) });
    await ctx.addInitScript((t) => { try { localStorage.setItem("filearr.theme", t); } catch {} }, theme);
    await ctx.addInitScript(observe);
    return ctx;
  };
  for (const t of pick(targets)) {
    const ctx = await fresh();
    const page = await ctx.newPage();
    await page.goto(`${base}/#/${t}`);
    await settle(page);
    const all = await page.evaluate(() => window.__ls);
    const { cls, win } = sessionCls(all.filter((e) => !e.input));
    const title = await page.title();
    out.push({ kind: "load", route: t, w, cls, title, top: top(win) });
    console.log(`${cls > 0.1 ? "OVER" : "ok  "} load   ${String(w).padEnd(4)} ${t.padEnd(22)} ${cls.toFixed(3)} [${title}]`);
    await ctx.close();
  }
  // Sub switches: from the first sub, click each other SubNav link.
  for (const p of Object.keys(SUBROUTES)) {
    const subs = SUBROUTES[p];
    for (const s of subs.slice(1)) {
      if (!pick([`${p}/${s}`]).length) continue;
      const ctx = await fresh();
      const page = await ctx.newPage();
      await page.goto(`${base}/#/${p}/${subs[0]}`);
      await settle(page);
      const t0 = await page.evaluate(() => performance.now());
      await page.getByRole("navigation", { name: new RegExp(`sections`) }).getByRole("link", { name: SUB_LABELS[s], exact: true }).click();
      await settle(page);
      const after = (await page.evaluate(() => window.__ls)).filter((e) => e.t > t0);
      const std = sessionCls(after.filter((e) => !e.input));
      const raw = sessionCls(after);
      out.push({ kind: "switch", route: `${p}/${subs[0]}→${s}`, w, cls: std.cls, raw: raw.cls, top: top(raw.win) });
      console.log(`${std.cls > 0.1 ? "OVER" : "ok  "} switch ${String(w).padEnd(4)} ${(p + "/" + subs[0] + "→" + s).padEnd(22)} ${std.cls.toFixed(3)} (raw ${raw.cls.toFixed(3)})`);
      await ctx.close();
    }
  }
  return out;
};
for (const r of await Promise.all(SIZES.map(runWidth))) results.push(...r);
await browser.close();
fs.writeFileSync(outFile, JSON.stringify({ theme, results }, null, 2));
const over = results.filter((r) => r.cls > 0.1);
console.log(`\n${results.length} measurements, ${over.length} over 0.1; worst ${results.reduce((a, b) => (b.cls > a.cls ? b : a)).route} ${Math.max(...results.map((r) => r.cls)).toFixed(3)}`);

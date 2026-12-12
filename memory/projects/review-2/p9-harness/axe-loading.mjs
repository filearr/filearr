// Task 11: axe color-contrast while the Agents fleet poll is in flight
// (DataTable dims rows/cards with opacity-60 while `loading`, which Fleet
// passes as !c.loaded). The summary response is held 3 s so the scan lands
// after the rows arrive but before the first refresh finishes.
// usage: STORAGE_STATE=… node axe-loading.mjs <baseUrl> <axe.min.js> <width> <theme> <png>
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const [base, axePath, w, theme, png] = process.argv.slice(2);
const b = await chromium.launch();
const ctx = await b.newContext({ storageState: process.env.STORAGE_STATE, viewport: { width: Number(w), height: 800 }, colorScheme: theme, serviceWorkers: "block" });
await ctx.addInitScript((t) => { try { localStorage.setItem("filearr.theme", t); } catch {} }, theme);
const page = await ctx.newPage();
// Hold the fleet summary 3 s: the table rows have arrived, but the first
// refresh (and so `loaded`) has not finished.
await page.route(/\/api\/v1\/agents\/summary/, async (r) => { await new Promise((res) => setTimeout(res, 3000)); await r.continue(); });
await page.goto(`${base}/#/agents/fleet`);
await page.locator("text=alpha.lan >> visible=true").first().waitFor();
await page.waitForTimeout(300);
await page.addScriptTag({ path: axePath });
const res = await page.evaluate(async () => { const r = await axe.run(document, { runOnly: { type: "rule", values: ["color-contrast"] } }); return r.violations.flatMap((v) => v.nodes.map((n) => `${n.any[0].data.fgColor} on ${n.any[0].data.bgColor} ${n.any[0].data.contrastRatio} ${n.html.slice(0, 60)}`)); });
const dim = await page.locator(".opacity-60").count();
await page.screenshot({ path: png });
console.log(`${w} ${theme}: ${res.length} color-contrast nodes while loading (opacity-60 elements: ${dim})`); console.log(res.slice(0, 3).join("\n"));
await b.close();

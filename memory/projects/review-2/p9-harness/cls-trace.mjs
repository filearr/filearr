// Task 11: trace a live CLS spike — API timeline + layout-shift entries + the
// main element's height/first heading every 50 ms.
// usage: STORAGE_STATE=… node cls-trace.mjs <baseUrl> <hash> <width> [png-prefix]
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const [base, hash, w, png] = process.argv.slice(2);
const b = await chromium.launch();
const ctx = await b.newContext({ storageState: process.env.STORAGE_STATE, viewport: { width: Number(w), height: 740 }, serviceWorkers: "block" });
await ctx.addInitScript(() => {
  window.__t = [];
  const t0 = performance.now();
  new PerformanceObserver((l) => { for (const e of l.getEntries()) window.__t.push(`${Math.round(e.startTime)} SHIFT ${e.value.toFixed(3)} ${(e.sources || []).map((s) => (s.node?.nodeType === 1 ? s.node.tagName + "." + (s.node.className + "").slice(0, 30) : "?") + ` ${Math.round(s.previousRect.y)}/${Math.round(s.previousRect.height)}→${Math.round(s.currentRect.y)}/${Math.round(s.currentRect.height)}`).join(" | ")}`); }).observe({ type: "layout-shift", buffered: true });
  let last = "";
  const tick = () => { const m = document.querySelector("main"); const s = m ? `main h${Math.round(m.getBoundingClientRect().height)} kids ${m.querySelectorAll("*").length} busy ${document.querySelectorAll("[aria-busy=true]").length} skel ${document.querySelectorAll(".animate-pulse").length}` : "no main"; if (s !== last) { window.__t.push(`${Math.round(performance.now())} DOM ${s}`); last = s; } if (performance.now() - t0 < 4000) setTimeout(tick, 30); };
  addEventListener("DOMContentLoaded", tick);
});
const page = await ctx.newPage();
const t0 = Date.now(); const net = [];
page.on("request", (r) => { if (r.url().includes("/api/")) net.push(`${Date.now() - t0} REQ ${new URL(r.url()).pathname}`); });
page.on("response", (r) => { if (r.url().includes("/api/")) net.push(`${Date.now() - t0} RES ${r.status()} ${new URL(r.url()).pathname}`); });
await page.goto(`${base}/${hash}`);
await page.waitForTimeout(3500);
console.log((await page.evaluate(() => window.__t)).join("\n"));
console.log("--- net (ms since goto)"); console.log(net.join("\n"));
if (png) await page.screenshot({ path: `${png}.png`, fullPage: true });
await b.close();

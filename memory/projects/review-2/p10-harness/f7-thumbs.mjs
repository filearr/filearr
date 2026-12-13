// Focus 7: Search grid over plain HTTP/1.1 (the backend directly): at most 4
// thumbnail requests in flight (THUMB_CONCURRENCY), and an API call fired
// while the tiles load completes promptly. In-flight is counted from request
// start to requestfinished/failed for /items/*/thumb. A tall viewport plus a
// slow scroll puts every tile in view (native lazy loading).
// usage: FILEARR_PASSWORD=… SEARCH_Q=tile node f7-thumbs.mjs <base> <out.json>
import fs from "node:fs";
import { chromium, login, sleep } from "./lib.mjs";
const [base, outFile] = process.argv.slice(2);
const Q = process.env.SEARCH_Q ?? "tile";
const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1600, height: 2400 }, serviceWorkers: "block" });
await login(ctx, base);
const page = await ctx.newPage();
let inFlight = 0, maxInFlight = 0, started = 0, done = 0;
const timeline = [];
const isThumb = (u) => /\/items\/[^/]+\/thumb/.test(u);
const log = [];
page.on("request", (r) => { if (isThumb(r.url())) { inFlight++; started++; maxInFlight = Math.max(maxInFlight, inFlight); timeline.push([Date.now(), inFlight]); log.push({ t: Date.now(), ev: "start", url: r.url().split("/items/")[1], inFlight }); } });
const end = (r) => { if (isThumb(r.url())) { inFlight--; done++; timeline.push([Date.now(), inFlight]); log.push({ t: Date.now(), ev: r.failure() ? "fail " + r.failure().errorText : "end", url: r.url().split("/items/")[1], inFlight }); } };
page.on("requestfinished", end);
page.on("requestfailed", end);
// HTTP version actually used (CDP)
const cdp = await ctx.newCDPSession(page);
await cdp.send("Network.enable");
const protocols = new Set();
cdp.on("Network.responseReceived", (e) => { if (isThumb(e.response.url)) protocols.add(e.response.protocol); });
// baseline API latency (idle)
await page.goto(`${base}/#/search`, { waitUntil: "load" });
await sleep(1500);
const apiTime = () => page.evaluate(async () => { const t = performance.now(); const r = await fetch("/api/v1/version", { cache: "no-store" }); await r.text(); return Math.round(performance.now() - t); });
const baseline = [await apiTime(), await apiTime(), await apiTime()];
// DIRECT_GRID=1 deep-links straight into the grid (#…&view=grid); otherwise the
// list renders first and Grid is clicked (list thumbs are torn down mid-load).
if (process.env.DIRECT_GRID) {
  await page.goto(`${base}/#/search?q=${Q}&view=grid`);
  await page.locator("#search-results").waitFor({ timeout: 10000 });
} else {
  await page.goto(`${base}/#/search?q=${Q}`);
  await page.locator("#search-results").waitFor({ timeout: 10000 });
  await page.getByRole("button", { name: "Grid", exact: true }).click();
}
// fire API calls while the tiles start loading
const during = [];
for (let i = 0; i < 6; i++) { await sleep(150); during.push({ ms: await apiTime(), thumbsInFlight: inFlight, thumbsDone: done }); }
for (let y = 0; y < 6; y++) { await page.mouse.wheel(0, 1200); await sleep(400); }
const t0 = Date.now();
while (done < started || started === 0) { if (Date.now() - t0 > 30000) break; await sleep(200); }
await sleep(500);
const tiles = await page.evaluate(() => document.querySelectorAll("#search-results img").length);
const loaded = await page.evaluate(() => [...document.querySelectorAll("#search-results img")].filter((i) => i.complete && i.naturalWidth > 0).length);
const res = { q: Q, protocols: [...protocols], thumbRequests: started, finished: done, maxInFlight, tiles, loaded, apiBaselineMs: baseline, apiDuringLoad: during, pass: maxInFlight <= 4 && started > 0 };
console.log(JSON.stringify(res, null, 2));
await page.screenshot({ path: outFile.replace(/\.json$/, ".png") });
fs.writeFileSync(outFile, JSON.stringify({ ...res, timeline, log }, null, 2));
await browser.close();

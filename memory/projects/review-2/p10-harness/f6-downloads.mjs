// Focus 6: a large export downloads by streaming (anchor download after a HEAD
// probe), not through a Blob; a failing export shows its error inline.
// Seed (caller): one complete export whose artifact is large (BIG_ROW regex
// matches its Size cell, default / MB/) and one complete export whose artifact
// file was removed (410 "export artifact missing"; FAIL_ROW, default / KB/).
// Records: URL.createObjectURL calls, every request to /exports/*/download with
// method + resourceType, CDP JS heap (Runtime.getHeapUsage) before/peak/after,
// the download event and the saved file size.
// usage: FILEARR_PASSWORD=… node f6-downloads.mjs <base> <outdir>
import fs from "node:fs";
import { chromium, login, sleep } from "./lib.mjs";
const [base, outDir] = process.argv.slice(2);
const BIG_ROW = new RegExp(process.env.BIG_ROW ?? "\\d MB");
const FAIL_ROW = new RegExp(process.env.FAIL_ROW ?? "\\d KB");
const res = {};
const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, serviceWorkers: "block", acceptDownloads: true });
await login(ctx, base);
await ctx.addInitScript(() => {
  window.__blobUrls = 0;
  const orig = URL.createObjectURL;
  URL.createObjectURL = function (...a) { window.__blobUrls++; return orig.apply(this, a); };
});
const page = await ctx.newPage();
const cdp = await ctx.newCDPSession(page);
await cdp.send("Runtime.enable");
const heap = async () => { await cdp.send("HeapProfiler.collectGarbage").catch(() => {}); const h = await cdp.send("Runtime.getHeapUsage"); return Math.round(h.usedSize / 1024) + " KiB"; };
const reqs = [];
page.on("request", (r) => { if (/\/exports\/[^/]+\/download/.test(r.url())) reqs.push({ method: r.method(), type: r.resourceType(), id: r.url().split("/exports/")[1].split("/")[0] }); });
page.on("response", (r) => { if (/\/exports\/[^/]+\/download/.test(r.url())) reqs.push({ status: r.status(), method: r.request().method(), type: r.request().resourceType() }); });
await page.goto(`${base}/#/reports`, { waitUntil: "load" });
const section = page.locator("section", { has: page.getByRole("heading", { name: "Exports" }) });
await section.locator("tr", { hasText: BIG_ROW }).first().waitFor({ timeout: 10000 });
await sleep(1000);
res.heapBefore = await heap();
// sample the heap without GC while the download runs
let peakUsed = 0;
let sampling = true;
const sampler = (async () => { while (sampling) { const h = await cdp.send("Runtime.getHeapUsage").catch(() => null); if (h) peakUsed = Math.max(peakUsed, h.usedSize); await sleep(100); } })();
const t0 = Date.now();
const [dl] = await Promise.all([
  page.waitForEvent("download", { timeout: 30000 }),
  section.locator("tr", { hasText: BIG_ROW }).first().getByRole("button", { name: "Download" }).click(),
]);
const saved = `${outDir}/f6-big-download.bin`;
await dl.saveAs(saved);
sampling = false;
await sampler;
res.big = { suggestedFilename: dl.suggestedFilename(), bytes: fs.statSync(saved).size, ms: Date.now() - t0, failure: await dl.failure() };
fs.unlinkSync(saved);
res.heapPeakDuring = Math.round(peakUsed / 1024) + " KiB";
res.heapAfter = await heap();
res.blobUrlsAfterBig = await page.evaluate(() => window.__blobUrls);
res.pageStillOn = page.url();
// failing export
const failBtn = section.locator("tr", { hasText: FAIL_ROW }).first().getByRole("button", { name: "Download" });
let failDl = null;
page.once("download", (d) => { failDl = d.suggestedFilename(); });
await failBtn.click();
await sleep(2500);
res.fail = { alert: (await section.getByRole("alert").allInnerTexts().catch(() => [])).join(" | ") || (await section.innerText()).split("\n").filter((l) => /missing|expired|410|gone/i.test(l)).join(" | "), downloadStarted: failDl };
await page.screenshot({ path: `${outDir}/f6-fail-inline.png`, fullPage: false });
await section.screenshot({ path: `${outDir}/f6-exports-section.png` });
res.blobUrlsTotal = await page.evaluate(() => window.__blobUrls);
res.requests = reqs;
console.log(JSON.stringify(res, null, 2));
fs.writeFileSync(`${outDir}/f6.json`, JSON.stringify(res, null, 2));
await browser.close();

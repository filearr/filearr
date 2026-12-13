// Focus 3: SW update offered, not forced; a missing lazy chunk recovers with
// exactly one reload. Drives a real (non-blocked) service worker against the
// backend-served build. The static dir swap is done by the caller between
// phases through the SWAP_CMD / DELETE_CMD shell commands (env), so this
// script stays free of paths.
// usage: FILEARR_PASSWORD=… SWAP_CMD='…' DELETE_CMD='…' DELETED_PAGE=taxonomy node f3-sw.mjs <base> <outdir>
import fs from "node:fs";
import { execSync } from "node:child_process";
import { chromium, login, sleep } from "./lib.mjs";
const [base, outDir] = process.argv.slice(2);
const log = [];
const note = (k, v) => { log.push({ k, v }); console.log(k, typeof v === "string" ? v : JSON.stringify(v)); };
const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
await login(ctx, base);
const page = await ctx.newPage();
let loads = 0;
page.on("load", () => { loads++; note("load-event", { n: loads, url: page.url() }); });
const entry = () => page.evaluate(() => document.querySelector('script[type="module"][src*="/assets/index-"]')?.getAttribute("src"));
const toastText = () => page.evaluate(() => [...document.querySelectorAll('[role="status"], [role="alert"], [data-sonner-toast], li, div')].map((e) => e.textContent?.trim() ?? "").find((t) => /new version of Filearr is available/.test(t) && t.length < 200) ?? null);

// ---- phase A: first visit, SW installs and controls -----------------------
await page.goto(`${base}/#/search`, { waitUntil: "load" });
await page.waitForFunction(() => navigator.serviceWorker.controller !== null, null, { timeout: 15000 });
note("A-entry", await entry());
note("A-controller", await page.evaluate(() => navigator.serviceWorker.controller.scriptURL));
// Visit two pages before the deploy so their lazy chunks are in the runtime cache.
for (const h of ["#/libraries", "#/jobs/queues", "#/search"]) { await page.evaluate((x) => { location.hash = x; }, h); await sleep(1500); }
await page.evaluate(() => { window.__marker = "still-A"; });
const loadsBefore = loads;

// ---- deploy B under the open tab ------------------------------------------
execSync(process.env.SWAP_CMD, { stdio: "inherit" });
note("swapped", "static -> build B");
await page.evaluate(() => navigator.serviceWorker.getRegistration().then((r) => r.update()));
const t0 = Date.now();
await page.waitForFunction(() => /new version of Filearr is available/.test(document.body.innerText), null, { timeout: 30000 });
note("toast-after-ms", Date.now() - t0);
note("toast-text", await toastText());
note("waiting-sw", await page.evaluate(() => navigator.serviceWorker.getRegistration().then((r) => ({ waiting: !!r.waiting, active: r.active?.state }))));
await page.screenshot({ path: `${outDir}/f3-toast.png` });
// nothing reloads until the click: wait 15 s, navigate inside the app
await sleep(5000);
await page.evaluate(() => { location.hash = "#/libraries"; });
await sleep(5000);
await page.evaluate(() => { location.hash = "#/jobs/queues"; });
await sleep(5000);
note("no-reload-15s", { loadsSinceA: loads - loadsBefore, marker: await page.evaluate(() => window.__marker ?? null), entry: await entry(), toastStillShown: /new version of Filearr is available/.test(await page.evaluate(() => document.body.innerText)) });
// ---- Reload ----------------------------------------------------------------
await page.getByRole("region", { name: "Notifications" }).getByRole("button", { name: "Reload", exact: true }).click();
await page.waitForFunction(() => window.__marker === undefined, null, { timeout: 20000 }).catch(() => {});
await page.waitForLoadState("load");
await sleep(1500);
note("after-reload", { loadsSinceA: loads - loadsBefore, marker: await page.evaluate(() => window.__marker ?? null), entry: await entry(), controller: await page.evaluate(() => navigator.serviceWorker.controller?.scriptURL), bundleVersion: await page.evaluate(async () => { const s = document.querySelector('script[type="module"][src*="/assets/index-"]').src; const t = await (await fetch(s)).text(); return ["1.2.3", "1.2.4"].filter((v) => t.includes(v)); }) });
await page.screenshot({ path: `${outDir}/f3-after-reload.png` });

// ---- preloadError: delete a lazy chunk this tab never loaded -------------
const deleted = process.env.DELETED_PAGE ?? "taxonomy";
execSync(process.env.DELETE_CMD, { stdio: "inherit" });
note("deleted-chunk-for", deleted);
await page.evaluate(() => { localStorage.removeItem("preloadReloadAt"); window.__marker = "before-preload"; });
const loadsP = loads;
const navs = [];
page.on("framenavigated", (f) => { if (f === page.mainFrame()) navs.push(f.url()); });
const chunkReqs = [];
page.on("response", (r) => { if (/\/assets\/TaxonomyPage-/.test(r.url())) chunkReqs.push(`${r.status()} ${r.url().split("/").pop()} sw=${r.fromServiceWorker()}`); });
await page.evaluate((d) => { location.hash = `#/${d}`; }, deleted);
await sleep(8000);
const stateText = await page.evaluate(() => document.querySelector("main")?.innerText ?? document.body.innerText);
note("preload", { reloads: loads - loadsP, navs, chunkReqs, mark: await page.evaluate(() => localStorage.getItem("preloadReloadAt")), stateBlock: stateText.slice(0, 300) });
await page.screenshot({ path: `${outDir}/f3-preload-stateblock.png` });
await sleep(5000);
note("preload-after-13s", { reloads: loads - loadsP });
// ---- stale tab: a page never visited before the deploy ---------------------
// Fresh tab on the current build, deploy again (SWAP2_CMD), then open a page
// whose chunk this tab never fetched. Records automatic reloads, what the
// page's own Reload button does, and whether the toast Reload recovers.
if (process.env.SWAP2_CMD) {
  // Own context: the preload mark the test above left in localStorage must
  // not suppress this tab's automatic reload.
  const ctx2 = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await login(ctx2, base);
  const p2 = await ctx2.newPage();
  let l2 = 0;
  p2.on("load", () => { l2++; note("p2-load", { n: l2, url: p2.url() }); });
  await p2.goto(`${base}/#/search`, { waitUntil: "load" });
  await p2.waitForFunction(() => navigator.serviceWorker.controller !== null, null, { timeout: 15000 });
  await sleep(1500);
  const e0 = await p2.evaluate(() => document.querySelector('script[type="module"][src*="/assets/index-"]')?.getAttribute("src"));
  execSync(process.env.SWAP2_CMD, { stdio: "inherit" });
  await p2.evaluate(() => navigator.serviceWorker.getRegistration().then((r) => r.update()));
  await p2.waitForFunction(() => /new version of Filearr is available/.test(document.body.innerText), null, { timeout: 30000 });
  const lBefore = l2;
  await p2.evaluate(() => { location.hash = "#/timeline"; });
  await sleep(6000);
  note("stale-unvisited", { autoReloads: l2 - lBefore, url: p2.url(), entry: await p2.evaluate(() => document.querySelector('script[type="module"][src*="/assets/index-"]')?.getAttribute("src")), entryBefore: e0, main: (await p2.evaluate(() => document.querySelector("main")?.innerText ?? "")).slice(0, 200), toast: /new version of Filearr is available/.test(await p2.evaluate(() => document.body.innerText)) });
  await p2.screenshot({ path: `${outDir}/f3-stale-unvisited.png` });
  const inPage = p2.locator("#main").getByRole("button", { name: "Reload", exact: true });
  if (await inPage.count()) {
    const lb = l2;
    await inPage.first().click();
    await sleep(5000);
    note("stale-inpage-reload", { reloads: l2 - lb, entry: await p2.evaluate(() => document.querySelector('script[type="module"][src*="/assets/index-"]')?.getAttribute("src")), main: (await p2.evaluate(() => document.querySelector("main")?.innerText ?? "")).slice(0, 200), toast: /new version of Filearr is available/.test(await p2.evaluate(() => document.body.innerText)) });
    await p2.screenshot({ path: `${outDir}/f3-stale-inpage-reload.png` });
  }
  const tb = p2.getByRole("region", { name: "Notifications" }).getByRole("button", { name: "Reload", exact: true });
  if (await tb.count()) {
    const lb = l2;
    await tb.click();
    await sleep(5000);
    note("stale-toast-reload", { reloads: l2 - lb, entry: await p2.evaluate(() => document.querySelector('script[type="module"][src*="/assets/index-"]')?.getAttribute("src")), main: (await p2.evaluate(() => document.querySelector("main")?.innerText ?? "")).slice(0, 200) });
    await p2.screenshot({ path: `${outDir}/f3-stale-toast-reload.png` });
  }
}
fs.writeFileSync(`${outDir}/f3-sw.json`, JSON.stringify(log, null, 2));
await browser.close();

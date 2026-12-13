// Fix wave C1: a tab under the OLD service worker after a deploy recovers onto
// the new build through the shared recover path (lib/swRecover.ts), with no
// loop. Real SW, backend-served build. The static-dir swaps are shell commands
// from the env so the script holds no paths:
//   RESET_CMD  put build A back (each scenario starts on A)
//   DEPLOY_CMD deploy build B
// usage: FILEARR_PASSWORD=… RESET_CMD='…' DEPLOY_CMD='…' node f3-recover.mjs <base> <outdir>
// Scenarios:
//   S1 guard:     tab on A, deploy B (toast), open a NEVER-visited page -> the
//                 preload guard's one reload activates B -> page renders on B.
//   S2 in-page:   same, but the guard's 60 s mark is already set (it declines),
//                 so the page-failed block shows; its Reload activates B.
//   S3 new tab:   tab 1 on A, deploy B, open tab 2 AFTER the deploy (still under
//                 the old SW), tab 2 opens a never-visited page -> recovers.
//   S4 boundary:  tab on A, visit Timeline, deploy B, Timeline throws in render
//                 (bad data) -> the boundary's Reload activates B.
// Each ends with a 10 s quiet period: no further loads (no loop).
import fs from "node:fs";
import { execSync } from "node:child_process";
import { chromium, login, sleep } from "./lib.mjs";

const [base, outDir] = process.argv.slice(2);
const results = {};
const note = (k, v) => {
  results[k] = v;
  console.log(k, JSON.stringify(v));
};
const browser = await chromium.launch();
const entry = (p) => p.evaluate(() => document.querySelector('script[type="module"][src*="/assets/index-"]')?.getAttribute("src"));
const version = (p) => p.evaluate(async () => {
  const s = document.querySelector('script[type="module"][src*="/assets/index-"]')?.src;
  if (!s) return null;
  const t = await (await fetch(s)).text();
  return ["1.2.3", "1.2.4"].filter((v) => t.includes(v));
});
const mainText = async (p) => (await p.evaluate(() => document.querySelector("main")?.innerText ?? "")).slice(0, 160);
const TOAST = /new version of Filearr is available/;

async function freshTab() {
  execSync(process.env.RESET_CMD, { stdio: "inherit" });
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await login(ctx, base);
  const p = await ctx.newPage();
  const loads = { n: 0 };
  p.on("load", () => loads.n++);
  await p.goto(`${base}/#/search`, { waitUntil: "load" });
  await p.waitForFunction(() => navigator.serviceWorker.controller !== null, null, { timeout: 15000 });
  await sleep(1500);
  return { ctx, p, loads };
}
async function deploy(p) {
  execSync(process.env.DEPLOY_CMD, { stdio: "inherit" });
  await p.evaluate(() => navigator.serviceWorker.getRegistration().then((r) => r.update()));
  await p.waitForFunction((re) => new RegExp(re).test(document.body.innerText), TOAST.source, { timeout: 30000 });
}
async function settle(name, p, loads, before, extra = {}) {
  await sleep(6000);
  const r = {
    loads: loads.n - before,
    entry: await entry(p),
    version: await version(p),
    url: p.url(),
    main: await mainText(p),
    toast: TOAST.test(await p.evaluate(() => document.body.innerText)),
    controller: await p.evaluate(() => navigator.serviceWorker.controller?.scriptURL ?? null),
    waiting: await p.evaluate(() => navigator.serviceWorker.getRegistration().then((r) => !!r?.waiting)),
    ...extra,
  };
  await p.screenshot({ path: `${outDir}/${name}.png` });
  const at = loads.n;
  await sleep(10000);
  r.loadsInQuiet10s = loads.n - at;
  note(name, r);
  return r;
}

// ---- S1: guard auto-recovery --------------------------------------------------
{
  const { ctx, p, loads } = await freshTab();
  const a = await entry(p);
  await deploy(p);
  const before = loads.n;
  await p.evaluate(() => { location.hash = "#/timeline"; });
  await settle("S1-guard-unvisited", p, loads, before, { entryA: a });
  await ctx.close();
}
// ---- S2: in-page Reload ------------------------------------------------------
{
  const { ctx, p, loads } = await freshTab();
  await deploy(p);
  // The guard already reloaded within 60 s: it declines, the block shows.
  await p.evaluate(() => localStorage.setItem("preloadReloadAt", String(Date.now())));
  const before = loads.n;
  await p.evaluate(() => { location.hash = "#/timeline"; });
  await sleep(3000);
  const block = { loadsBeforeClick: loads.n - before, main: await mainText(p) };
  await p.screenshot({ path: `${outDir}/S2-block.png` });
  const btn = p.locator("#main").getByRole("button", { name: "Reload", exact: true });
  block.button = await btn.count();
  if (block.button) await btn.first().click();
  await settle("S2-inpage-reload", p, loads, before, { block });
  await ctx.close();
}
// ---- S3: a tab opened after the deploy ---------------------------------------
{
  const { ctx, p: tab1, loads: loads1 } = await freshTab();
  execSync(process.env.DEPLOY_CMD, { stdio: "inherit" });
  const tab2 = await ctx.newPage();
  const loads2 = { n: 0 };
  tab2.on("load", () => loads2.n++);
  await tab2.goto(`${base}/#/search`, { waitUntil: "load" });
  await sleep(4000);
  const opened = {
    entry: await entry(tab2),
    version: await version(tab2),
    controller: await tab2.evaluate(() => navigator.serviceWorker.controller?.scriptURL ?? null),
    waiting: await tab2.evaluate(() => navigator.serviceWorker.getRegistration().then((r) => !!r?.waiting)),
  };
  const before = loads2.n;
  const t1before = loads1.n;
  await tab2.evaluate(() => { location.hash = "#/taxonomy"; });
  await settle("S3-new-tab-unvisited", tab2, loads2, before, { opened });
  note("S3-tab1", { loads: loads1.n - t1before, version: await version(tab1) });
  await ctx.close();
}
// ---- S4: error boundary Reload -------------------------------------------------
{
  const { ctx, p, loads } = await freshTab();
  await p.evaluate(() => { location.hash = "#/timeline"; });
  await sleep(2500);
  await p.evaluate(() => { location.hash = "#/search"; });
  await sleep(1000);
  await deploy(p);
  await p.route("**/api/v1/stats/timeline**", (r) => r.fulfill({ status: 200, contentType: "application/json", body: '{"invalid_count":0}' }));
  const before = loads.n;
  await p.evaluate(() => { location.hash = "#/timeline"; });
  await sleep(2500);
  const boundary = { main: await mainText(p), loadsBeforeClick: loads.n - before };
  await p.unroute("**/api/v1/stats/timeline**");
  const btn = p.locator("#main").getByRole("button", { name: "Reload", exact: true });
  boundary.button = await btn.count();
  if (boundary.button) await btn.first().click();
  await settle("S4-boundary-reload", p, loads, before, { boundary });
  await ctx.close();
}
fs.writeFileSync(`${outDir}/f3-recover.json`, JSON.stringify(results, null, 2));
await browser.close();

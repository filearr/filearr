// Focus 5: a render throw from a real data path. /api/v1/stats/timeline is
// answered with a body missing `buckets` (API shape drift), so TimelinePage's
// $derived `data.buckets.map` throws during render. Checks: boundary
// StateBlock, nav still works, Try again recovers once the API is sane, and
// About's "Copy as Markdown" lists the error with no query string (the hash
// carries a ?probe= marker that must not appear).
// usage: FILEARR_PASSWORD=… node f5-boundary.mjs <base> <outdir>
import fs from "node:fs";
import { chromium, login, sleep } from "./lib.mjs";
const [base, outDir] = process.argv.slice(2);
const MARK = "PROBE_SECRET_7731";
const res = {};
const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, serviceWorkers: "block" });
await ctx.grantPermissions(["clipboard-read", "clipboard-write"], { origin: base });
await login(ctx, base);
const page = await ctx.newPage();
const pageErrors = [];
page.on("pageerror", (e) => pageErrors.push(String(e).slice(0, 200)));
const corrupt = (route) => route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ invalid_count: 0 }) });
await page.route(/\/api\/v1\/stats\/timeline/, corrupt);
const mainText = () => page.evaluate(() => document.querySelector("main")?.innerText ?? "");
await page.goto(`${base}/#/timeline?probe=${MARK}`, { waitUntil: "load" });
await sleep(2500);
let t = await mainText();
res.boundary = { shown: t.includes("Something went wrong on this page"), tryAgain: await page.getByRole("button", { name: "Try again" }).count(), reload: await page.locator("main").getByRole("button", { name: "Reload" }).count(), url: page.url() };
await page.screenshot({ path: `${outDir}/f5-boundary.png` });
// nav works while the page is broken
await page.locator("nav").getByRole("link", { name: "Search", exact: true }).first().click();
await sleep(1500);
t = await mainText();
res.navAway = { url: page.url(), searchShown: /Search your library|Search/.test(t), boundaryGone: !t.includes("Something went wrong") };
await page.locator("nav").getByRole("link", { name: "Timeline", exact: true }).first().click();
await sleep(2000);
res.navBack = { boundaryAgain: (await mainText()).includes("Something went wrong on this page") };
// fix the data, Try again
await page.unroute(/\/api\/v1\/stats\/timeline/);
await page.getByRole("button", { name: "Try again" }).click();
await sleep(2500);
t = await mainText();
res.tryAgain = { boundaryGone: !t.includes("Something went wrong"), timelineShown: /Click a bar to filter Search/.test(t), bars: await page.locator("main svg rect, main [role=img], main button[aria-label]").count() };
await page.screenshot({ path: `${outDir}/f5-tryagain.png` });
// About markdown
await page.goto(`${base}/#/about`);
await sleep(2500);
await page.getByRole("button", { name: /Copy as Markdown/ }).click();
await sleep(800);
const md = await page.evaluate(() => navigator.clipboard.readText());
fs.writeFileSync(`${outDir}/f5-about.md`, md);
const sect = md.slice(md.indexOf("Recent client errors"));
res.about = { hasSection: md.includes("Recent client errors"), mentionsBuckets: /buckets/.test(sect), hasMark: md.includes(MARK), queryStringsInSection: (sect.match(/\?[A-Za-z0-9_]+=/g) ?? []), routeLines: sect.split("\n").filter((l) => /timeline/.test(l)).slice(0, 5) };
res.pageErrors = pageErrors;
console.log(JSON.stringify(res, null, 2));
fs.writeFileSync(`${outDir}/f5.json`, JSON.stringify(res, null, 2));
await browser.close();

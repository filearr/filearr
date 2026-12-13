// Focus 2: every route and sub × light/dark → 0 CSP violations (console
// "Refused to …"/"Content Security Policy" messages AND securitypolicyviolation
// events from an init script), plus Search list/grid/map(tiles on), item
// detail, /api/docs and /docs/. The map state records every tile request and
// whether its <img> loaded; a second map pass fulfils tiles from a stub PNG so
// a missing internet egress cannot hide a CSP block.
// usage: FILEARR_PASSWORD=… BROWSE=browse/<lib>/ node --experimental-strip-types f2-csp.mjs <base> <out.json>
import fs from "node:fs";
import { chromium, login, targets, cspCollector, sleep } from "./lib.mjs";
const [base, outFile] = process.argv.slice(2);
const SEARCH_Q = process.env.SEARCH_Q ?? "photo";
const PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==", "base64");
const browser = await chromium.launch();
const results = [];
const all = await targets();
for (const theme of ["light", "dark"]) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, colorScheme: theme });
  await login(ctx, base);
  await ctx.addInitScript(cspCollector);
  await ctx.addInitScript((t) => { try { localStorage.setItem("theme", t); localStorage.setItem("mapTiles", "on"); } catch {} }, theme);
  const run = async (name, url, extra) => {
    const page = await ctx.newPage();
    const consoleCsp = [];
    const errors = [];
    page.on("console", (m) => { const t = m.text(); if (/Content Security Policy|Refused to/i.test(t)) consoleCsp.push(t.slice(0, 300)); });
    page.on("pageerror", (e) => errors.push(String(e).slice(0, 200)));
    await page.goto(url, { waitUntil: "load" });
    await sleep(1500);
    let info = {};
    if (extra) info = (await extra(page)) ?? {};
    await sleep(500);
    const events = await page.evaluate(() => window.__csp ?? null);
    const dark = await page.evaluate(() => document.documentElement.classList.contains("dark"));
    const title = await page.title();
    const r = { name, theme, title, dark, consoleCsp, events, errors, ...info, pass: consoleCsp.length === 0 && Array.isArray(events) && events.length === 0 };
    results.push(r);
    console.log(`${r.pass ? "pass" : "FAIL"} ${theme.padEnd(5)} ${name.padEnd(24)} console ${consoleCsp.length} events ${events?.length} dark ${dark} ${title}${Object.keys(info).length ? " " + JSON.stringify(info) : ""}`);
    await page.close();
  };
  const only = process.env.ONLY ? process.env.ONLY.split(",") : null;
  const want = (n) => !only || only.includes(n);
  for (const t of all) if (want(t)) await run(t, `${base}/#/${t}`);
  if (want("search-results")) await run("search-results", `${base}/#/search?q=${SEARCH_Q}`, async (p) => { await p.locator("#search-results").waitFor({ timeout: 5000 }).catch(() => {}); });
  if (want("search-grid")) await run("search-grid", `${base}/#/search?q=${SEARCH_Q}`, async (p) => {
    await p.getByRole("button", { name: "Grid", exact: true }).click(); await sleep(2000);
    return { imgs: await p.evaluate(() => [...document.querySelectorAll("#search-results img")].filter((i) => i.complete && i.naturalWidth > 0).length) };
  });
  if (want("item-detail")) await run("item-detail", `${base}/#/search?q=${SEARCH_Q}`, async (p) => {
    await p.locator("#search-results").waitFor({ timeout: 5000 });
    await p.locator("#search-results [role=row], #search-results li, #search-results tr").nth(1).click().catch(() => {});
    await sleep(1500);
    return { dialog: await p.locator("[role=dialog]").count() };
  });
  for (const stub of [false, true]) {
    if (want(stub ? "map-tiles-stubbed" : "map-tiles-real")) await run(stub ? "map-tiles-stubbed" : "map-tiles-real", `${base}/#/search?q=${SEARCH_Q}`, async (p) => {
      const tileReqs = [];
      p.on("request", (rq) => { if (/tile\.openstreetmap\.org/.test(rq.url())) tileReqs.push(rq.url()); });
      const failed = [];
      const ok = [];
      p.on("response", (rs) => { if (/tile\.openstreetmap\.org/.test(rs.url()) && rs.status() === 200) ok.push(rs.url()); });
      p.on("requestfailed", (rq) => { if (/tile\.openstreetmap\.org/.test(rq.url())) failed.push(rq.failure()?.errorText); });
      if (stub) await p.route(/tile\.openstreetmap\.org/, (route) => route.fulfill({ status: 200, contentType: "image/png", body: PNG }));
      await p.getByRole("button", { name: "Map", exact: true }).click();
      await sleep(4000);
      // Tiles are SVG <image> elements; "loaded" = a tile response arrived
      // (status 200), which a CSP img-src block would have prevented.
      const imgs = await p.evaluate(() => [...document.querySelectorAll("svg image")].filter((i) => /tile\.openstreetmap/.test(i.getAttribute("href") ?? "")).length);
      await p.screenshot({ path: outFile.replace(/\.json$/, `-${stub ? "map-stub" : "map-real"}-${theme}.png`) });
      return { tileRequests: tileReqs.length, tileImgs: imgs, tileResponses200: ok.length, tileFailures: [...new Set(failed)] };
    });
  }
  if (want("api-docs")) await run("api-docs", `${base}/api/docs`, async () => { await sleep(1500); });
  if (want("docs-site")) await run("docs-site", `${base}/docs/`);
  await ctx.close();
}
fs.writeFileSync(outFile, JSON.stringify(results, null, 2));
const fails = results.filter((r) => !r.pass);
console.log(`${results.length - fails.length}/${results.length} pass`);
await browser.close();

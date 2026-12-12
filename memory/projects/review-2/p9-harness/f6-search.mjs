// Task 11 flow 6 (Search, live stack). Needs seed_copies.py: photo_03.png in
// Sample Media (Photos/2025 and Docs/dupes) and in Archive (Old Photos/…), share
// prefixes on both libraries, and the "Size test" library (1 KB + 100 GiB).
// usage: ADMIN_STATE=… node f6-search.mjs <baseUrl> <shotDir>
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const [base, shots] = process.argv.slice(2);
const out = []; let fails = 0;
const check = (name, ok, detail) => { out.push({ name, ok, detail }); if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${detail ? " — " + detail : ""}`); };
const browser = await chromium.launch();
const ctx = await browser.newContext({ storageState: process.env.ADMIN_STATE, viewport: { width: 1280, height: 900 }, serviceWorkers: "block" });
await ctx.grantPermissions(["clipboard-read", "clipboard-write"], { origin: base });
const page = await ctx.newPage();
const errors = []; page.on("pageerror", (e) => errors.push(e.message));
const settle = async () => { await page.waitForLoadState("networkidle").catch(() => {}); await page.waitForTimeout(400); };
const clip = async () => page.evaluate(() => navigator.clipboard.readText());
const clear = async () => page.evaluate(() => navigator.clipboard.writeText("<empty>"));
const rowOf = (loc) => page.locator("#search-results [role=row]").filter({ hasText: loc });

// --- 6a: one copy path across row, Copies and detail, per format
const SUBJECTS = { dupes: "Docs/dupes/photo_03.png", archive: "Old Photos/photo_03 (copy).png" };
for (const fmt of ["url", "unc"]) {
  await page.goto(`${base}/#/search?q=photo_03`); await settle();
  await page.locator("header [aria-haspopup]").last().click();
  await page.getByLabel("Paths", { exact: true }).selectOption(fmt);
  await page.keyboard.press("Escape"); await settle();
  const got = {};
  for (const [k, loc] of Object.entries(SUBJECTS)) {
    await clear();
    await rowOf(loc).getByRole("button", { name: "Copy path" }).click({ force: true });
    await page.waitForTimeout(250);
    got[k] = { row: await clip() };
  }
  // Copies list in the detail of the Photos/2025 original.
  await rowOf("Photos/2025/photo_03.png").getByText("photo_03.png", { exact: true }).first().click();
  await settle();
  const copiesHead = page.getByRole("heading", { name: /\d+ copies/ });
  await copiesHead.waitFor({ timeout: 5000 });
  const items = copiesHead.locator("..").locator("li");
  for (let i = 0; i < await items.count(); i++) {
    const li = items.nth(i);
    const shown = await li.locator("span.font-mono").getAttribute("title");
    await clear(); await li.getByRole("button", { name: "Copy path" }).click(); await page.waitForTimeout(250);
    const k = shown.includes("dupes") ? "dupes" : shown.includes("photo_03 (copy)") || shown.includes("photo_03%20(copy)") ? "archive" : `other${i}`;
    got[k] = { ...(got[k] ?? {}), copies: await clip(), copiesShown: shown };
  }
  await page.screenshot({ path: `${shots}/f6a-copies-${fmt}.png` });
  await page.keyboard.press("Escape"); await settle();
  // Each copy's own detail: the breadcrumb file Copy path.
  for (const [k, loc] of Object.entries(SUBJECTS)) {
    await rowOf(loc).getByText(loc.split("/").pop(), { exact: true }).first().click(); await settle();
    await clear();
    await page.getByRole("link", { name: "Open folder" }).locator("..").getByRole("button", { name: "Copy path" }).click();
    await page.waitForTimeout(250);
    got[k].detail = await clip();
    await page.keyboard.press("Escape"); await settle();
  }
  for (const [k, g] of Object.entries(got)) {
    const same = g.row && g.row === g.copies && g.row === g.detail && g.row === g.copiesShown && g.row !== "<empty>";
    check(`6a ${fmt}: ${k} copy path identical in row, Copies and detail`, same, JSON.stringify(g));
  }
}

// --- 6b: grid Up/Down on a 4-column layout
await page.setViewportSize({ width: 900, height: 900 });
await page.goto(`${base}/#/search?q=photo`); await settle();
await page.getByRole("button", { name: "Grid", exact: true }).click(); await settle();
const grid = page.locator("#search-results");
const cols = await grid.evaluate((el) => getComputedStyle(el).gridTemplateColumns.split(" ").length);
const nRows = await grid.locator("[role=row]").count();
await grid.focus();
const active = async () => grid.evaluate((el) => {
  const id = el.getAttribute("aria-activedescendant");
  const rows = [...el.querySelectorAll("[role=row]")];
  return { id, idx: rows.findIndex((r) => r.id === id), exists: !!(id && document.getElementById(id)) };
});
const a0 = await active();
await page.keyboard.press("ArrowDown"); await page.waitForTimeout(150);
const a1 = await active();
await page.keyboard.press("ArrowUp"); await page.waitForTimeout(150);
const a2 = await active();
await page.keyboard.press("ArrowRight"); await page.waitForTimeout(150);
const a3 = await active();
await page.keyboard.press("ArrowDown"); await page.waitForTimeout(150);
const a4 = await active();
check("6b grid has 4 columns at 900 px", cols === 4, `cols ${cols}, ${nRows} tiles`);
check("6b Down moves one row, Up moves back (active descendant valid)",
  a0.exists && a1.exists && a1.idx - a0.idx === cols && a2.idx === a0.idx && a4.idx - a3.idx === cols,
  `start ${a0.idx} → Down ${a1.idx} → Up ${a2.idx} → Right ${a3.idx} → Down ${a4.idx}`);
await page.screenshot({ path: `${shots}/f6b-grid-900.png` });
await page.setViewportSize({ width: 1280, height: 900 });

// --- 6c: the size slider reaches 1 KB and 100 GB (pointer drags to each end)
const sreq = []; page.on("request", (r) => { if (r.url().includes("/api/v1/search")) sreq.push(decodeURIComponent(r.url()).split("?")[1]); });
const sizeState = async () => [await page.getByLabel("Minimum file size").getAttribute("aria-valuetext"), await page.getByLabel("Maximum file size").getAttribute("aria-valuetext")];
const openSize = async () => { await page.goto(`${base}/#/search?q=sizetest`); await page.reload(); await settle(); const f = page.getByRole("button", { name: "Filters ▾", exact: true }); if (await f.isVisible()) await f.click(); await page.getByLabel("Minimum file size").waitFor(); await page.waitForTimeout(300); };
const drag = async (label, toFrac) => {
  const el = page.getByLabel(label); const bb = await el.boundingBox();
  const fromFrac = label.startsWith("Min") ? 0 : 1;
  await page.mouse.move(bb.x + 2 + fromFrac * (bb.width - 4), bb.y + bb.height / 2); await page.mouse.down();
  await page.mouse.move(bb.x + toFrac * bb.width + (toFrac ? 10 : -10), bb.y + bb.height / 2, { steps: 10 }); await page.mouse.up();
  await page.waitForTimeout(1200);
};
await openSize();
const initial = await sizeState();
sreq.length = 0; await drag("Minimum file size", 1); const minEnd = await sizeState(); const minReq = sreq.at(-1);
await page.screenshot({ path: `${shots}/f6c-size-min-at-100GB.png` });
await openSize();
sreq.length = 0; await drag("Maximum file size", 0); const maxEnd = await sizeState(); const maxReq = sreq.at(-1);
await page.screenshot({ path: `${shots}/f6c-size-max-at-1KB.png` });
check("6c size slider reaches 1 KB and 100 GB", initial[0] === "1 KB" && initial[1] === "100 GB" && minEnd[0] === "100 GB" && maxEnd[1] === "1 KB" && /size_gte=107374182400/.test(minReq) && /size_lte=1024\b/.test(maxReq),
  `bounds ${initial}; min dragged right → ${minEnd} (${minReq}); max dragged left → ${maxEnd} (${maxReq})`);

// --- 6d (extra, found by acceptance): a keyboard End/Home as the FIRST slider
// change keeps the slider where it was put (no snap-back to a pending chip)
await openSize();
sreq.length = 0;
await page.getByLabel("Minimum file size").focus(); await page.keyboard.press("End"); await page.waitForTimeout(1500);
const kb = await sizeState();
const chip = await page.getByText(/^size ≥/).count();
check("6d keyboard End on the min slider stays at 100 GB (one request, no pending chip)", kb[0] === "100 GB" && chip === 0 && sreq.length === 1,
  `after End: ${kb}; pending chip ${chip}; requests ${JSON.stringify(sreq)}; hash ${await page.evaluate(() => location.hash)}`);
await page.screenshot({ path: `${shots}/f6d-keyboard-end.png` });
// Fix wave: the same for Home on the max slider.
await openSize();
sreq.length = 0;
await page.getByLabel("Maximum file size").focus(); await page.keyboard.press("Home"); await page.waitForTimeout(1500);
const kh = await sizeState();
const chipH = await page.getByText(/^size ≤/).count();
check("6d keyboard Home on the max slider stays at 1 KB (one request, no pending chip)", kh[1] === "1 KB" && chipH === 0 && sreq.length === 1,
  `after Home: ${kh}; pending chip ${chipH}; requests ${JSON.stringify(sreq)}; hash ${await page.evaluate(() => location.hash)}`);
check("6 no page errors", errors.length === 0, errors.join(" | "));
await browser.close();
console.log(`\n${out.length - fails}/${out.length} checks pass`);
process.exitCode = fails ? 1 : 0;

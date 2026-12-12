// Task 11 flow 1: deep links open directly, carry the right title and survive
// reload; Back/Forward walk subs; a non-admin opening #/admin (and the other
// sub-routed pages) never meets a 403 — neither a response nor a banner.
// usage: ADMIN_STATE=… EDITOR_STATE=… VIEWER_STATE=… node f1-deeplinks.mjs <baseUrl> <shotDir>
// (storage states from login.mjs; no credentials here)
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const [base, shots] = process.argv.slice(2);
const NEEDS_ADMIN = "This page needs the admin role.";
const browser = await chromium.launch();
const out = []; let fails = 0;
const check = (name, ok, detail) => { out.push({ name, ok, detail }); if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${detail ? " — " + detail : ""}`); };
const session = async (stateEnv) => {
  const ctx = await browser.newContext({ storageState: process.env[stateEnv], viewport: { width: 1280, height: 900 }, serviceWorkers: "block" });
  const page = await ctx.newPage();
  const forbidden = [];
  page.on("response", (r) => { if (r.url().includes("/api/") && (r.status() === 403 || r.status() === 401)) forbidden.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname}`); });
  return { ctx, page, forbidden };
};
const settle = async (p) => { await p.waitForLoadState("networkidle").catch(() => {}); await p.waitForTimeout(500); };
const state = (p) => p.evaluate(() => ({
  hash: location.hash, title: document.title,
  h1: document.querySelector("main h1, main h2")?.textContent?.trim() ?? null,
  current: [...document.querySelectorAll('nav[aria-label$="sections"] a[aria-current="page"]')].map((a) => a.textContent.trim()),
  banner403: /\b403\b|forbidden|not allowed/i.test(document.querySelector("main")?.innerText ?? ""),
}));

// --- admin: direct open + reload
{
  const { ctx, page, forbidden } = await session("ADMIN_STATE");
  for (const [hash, title, sub] of [["#/admin/audit", "Audit · Admin · Filearr", "Audit"], ["#/jobs/backups", "Backups · Jobs · Filearr", "Backups"], ["#/agents/groups", "Groups · Agents · Filearr", "Groups"]]) {
    await page.goto(`${base}/${hash}`); await settle(page);
    const s1 = await state(page);
    check(`admin open ${hash}`, s1.hash === hash && s1.title === title && s1.current.includes(sub), JSON.stringify(s1));
    await page.reload(); await settle(page);
    const s2 = await state(page);
    check(`admin reload ${hash}`, s2.hash === hash && s2.title === title && s2.current.includes(sub), JSON.stringify(s2));
    await page.screenshot({ path: `${shots}/f1-${hash.slice(2).replace("/", "-")}.png` });
  }
  // Back / Forward through subs (SubNav clicks)
  await page.goto(`${base}/#/admin/users`); await settle(page);
  const nav = page.getByRole("navigation", { name: /sections/ });
  await nav.getByRole("link", { name: "Audit", exact: true }).click(); await settle(page);
  await nav.getByRole("link", { name: "Sessions", exact: true }).click(); await settle(page);
  const walk = [];
  walk.push(await state(page));
  await page.goBack(); await settle(page); walk.push(await state(page));
  await page.goBack(); await settle(page); walk.push(await state(page));
  await page.goForward(); await settle(page); walk.push(await state(page));
  await page.goForward(); await settle(page); walk.push(await state(page));
  const want = [["#/admin/sessions", "Sessions"], ["#/admin/audit", "Audit"], ["#/admin/users", "Users"], ["#/admin/audit", "Audit"], ["#/admin/sessions", "Sessions"]];
  check("admin back/forward walks subs", walk.every((s, i) => s.hash === want[i][0] && s.title.startsWith(want[i][1] + " · Admin") && s.current.includes(want[i][1])), walk.map((s) => `${s.hash} "${s.title}" [${s.current}]`).join(" | "));
  // Back across pages: jobs sub -> agents sub -> back
  await page.goto(`${base}/#/jobs/backups`); await settle(page);
  await page.getByRole("navigation", { name: /sections/ }).getByRole("link", { name: "System", exact: true }).click(); await settle(page);
  await page.goBack(); await settle(page);
  const jb = await state(page);
  check("admin back from jobs/system to jobs/backups", jb.hash === "#/jobs/backups" && jb.current.includes("Backups"), `${jb.hash} "${jb.title}"`);
  check("admin: no 401/403 responses", forbidden.length === 0, forbidden.join(", "));
  await ctx.close();
}

// --- editor and viewer: #/admin, #/admin/audit, #/agents/groups, #/jobs/backups
for (const [who, env] of [["editor", "EDITOR_STATE"], ["viewer", "VIEWER_STATE"]]) {
  const { ctx, page, forbidden } = await session(env);
  for (const hash of ["#/admin", "#/admin/audit", "#/agents", "#/agents/groups"]) {
    await page.goto(`${base}/${hash}`); await settle(page);
    const s = await state(page);
    const text = await page.locator("main").innerText();
    check(`${who} ${hash} → needs-admin StateBlock, no 403 banner`, text.includes(NEEDS_ADMIN) && !s.banner403, `${s.hash} "${s.title}"`);
    await page.screenshot({ path: `${shots}/f1-${who}-${hash.slice(2).replace("/", "-")}.png` });
  }
  // Jobs is open to everyone but Backups is admin-only: lands on a sub they may see.
  for (const hash of ["#/jobs", "#/jobs/backups"]) {
    await page.goto(`${base}/${hash}`); await settle(page);
    const s = await state(page);
    check(`${who} ${hash} → a sub they may see`, s.current.length === 1 && s.current[0] !== "Backups" && !s.banner403 && /· Jobs · Filearr$/.test(s.title), `${s.hash} "${s.title}" [${s.current}]`);
    await page.screenshot({ path: `${shots}/f1-${who}-${hash.slice(2).replace("/", "-")}.png` });
  }
  const navText = await page.getByRole("navigation", { name: "Primary" }).first().innerText();
  check(`${who}: Admin/Agents not in the nav`, !/\bAdmin\b/.test(navText) && !/\bAgents\b/.test(navText), navText.replace(/\s+/g, " "));
  check(`${who}: no 401/403 responses`, forbidden.length === 0, forbidden.join(", "));
  await ctx.close();
}
await browser.close();
console.log(`\n${out.length - fails}/${out.length} checks pass`);
process.exitCode = fails ? 1 : 0;

// Task 11 flow 2 (Agents, live stack). Needs an active agent "alpha" in the
// config group "Fleet A" (seed_agents.py) and psql access to the stack's DB to
// age last_seen_at (there is no real agent checking in).
// usage: ADMIN_STATE=… PGURL=postgresql://… node f2-agents.mjs <baseUrl> <shotDir>
import { createRequire } from "node:module";
import { execFileSync } from "node:child_process";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const [base, shots] = process.argv.slice(2);
const sql = (q) => execFileSync("psql", [process.env.PGURL, "-Atc", q]).toString().trim();
const alpha = sql("SELECT id FROM agents WHERE name='alpha'");
const out = []; let fails = 0;
const check = (name, ok, detail) => { out.push({ name, ok, detail }); if (!ok) fails++; console.log(`${ok ? "PASS" : "FAIL"} ${name}${detail ? " — " + detail : ""}`); };
const browser = await chromium.launch();
const ctx = await browser.newContext({ storageState: process.env.ADMIN_STATE, viewport: { width: 1280, height: 900 }, serviceWorkers: "block" });
const page = await ctx.newPage();
const reqs = [];
page.on("request", (r) => { if (r.url().includes("/api/")) reqs.push({ t: Date.now(), m: r.method(), p: new URL(r.url()).pathname }); });
const settle = async () => { await page.waitForLoadState("networkidle").catch(() => {}); await page.waitForTimeout(400); };
const row = () => page.getByRole("row").filter({ has: page.getByText("alpha.lan", { exact: true }) });
const subnav = () => page.getByRole("navigation", { name: /sections/ });

// --- 2a: offline within one poll (15 s)
sql(`UPDATE agents SET last_seen_at = now() WHERE id='${alpha}'`);
await page.goto(`${base}/#/agents/fleet`); await settle();
check("2a alpha online at start", /online/.test(await row().innerText()), (await row().innerText()).replace(/\s+/g, " "));
const t0 = Date.now();
sql(`UPDATE agents SET last_seen_at = now() - interval '10 minutes' WHERE id='${alpha}'`);
let seen = null;
while (Date.now() - t0 < 40000) {
  const txt = (await row().innerText()).replace(/\s+/g, " ");
  if (/offline/.test(txt) && !/\bonline\b/.test(txt)) { seen = Date.now() - t0; break; }
  await page.waitForTimeout(250);
}
const pollReqs = reqs.filter((r) => r.t >= t0 && r.p === "/api/v1/agents").length;
check("2a offline shows within one poll (≤ 15 s + render)", seen !== null && seen <= 16000, `shown after ${seen} ms; ${pollReqs} GET /agents since the change; row: ${(await row().innerText()).replace(/\s+/g, " ")}; tiles: ${(await page.getByText(/^Disconnected$/).locator("..").innerText()).replace(/\s+/g, " ")}`);
await page.screenshot({ path: `${shots}/f2a-offline.png` });
sql(`UPDATE agents SET last_seen_at = now() WHERE id='${alpha}'`);

// --- 2b: a group publish on Groups invalidates the effective config on Fleet
await page.goto(`${base}/#/agents/fleet`); await settle();
await row().getByRole("button", { name: "details", exact: true }).click(); await settle();
const effBtn = page.getByRole("button", { name: /Effective configuration/ });
await effBtn.click(); await page.waitForTimeout(300);
const layers0 = await page.getByText(/^Layers:/).locator("..").innerText();
const gen0 = await page.getByText(/^generation/).first().innerText();
const effPath = `/api/v1/agents/${alpha}/effective-config`;
await subnav().getByRole("link", { name: "Groups", exact: true }).click(); await settle();
const grow = page.getByRole("row").filter({ has: page.getByText("Fleet A", { exact: true }) });
await grow.getByRole("button", { name: "edit", exact: true }).click(); await page.waitForTimeout(500);
await page.getByRole("button", { name: /Log level \(delivery settings\)/ }).click();
const cur = await page.getByLabel("Log level", { exact: true }).inputValue();
const next = cur === "debug" ? "warn" : "debug";
await page.getByLabel("Log level", { exact: true }).selectOption(next);
await page.getByRole("button", { name: "Save & apply now" }).click();
await page.getByRole("button", { name: /^Apply to \d+ agents?$/ }).click();
await settle();
const tPub = Date.now();
check("2b publish accepted", !(await page.getByRole("dialog").isVisible().catch(() => false)), `log_level ${cur || "(unset)"} → ${next}`);
await subnav().getByRole("link", { name: "Fleet", exact: true }).click(); await settle();
await page.waitForTimeout(500);
const refetched = reqs.filter((r) => r.t >= tPub && r.p === effPath).length;
// The expanded row (and its full view) stays open across the switch.
if (!(await page.getByText(/^Layers:/).isVisible().catch(() => false))) await page.getByRole("button", { name: /Effective configuration/ }).click();
const layers1 = await page.getByText(/^Layers:/).locator("..").innerText();
const gen1 = await page.getByText(/^generation/).first().innerText();
const logShown = await page.locator("main").innerText();
check("2b effective config refetched and changed after switching back to Fleet", refetched >= 1 && layers1 !== layers0 && gen1 !== gen0,
  `GET effective-config after publish: ${refetched}; before [${layers0.replace(/\s+/g, " ")}; ${gen0}] after [${layers1.replace(/\s+/g, " ")}; ${gen1}]; log level ${next} shown: ${logShown.includes(next)}`);
await page.screenshot({ path: `${shots}/f2b-fleet-after-publish.png`, fullPage: true });

// --- 2c: on Enrollment the poll does not fetch the expanded row's detail
const tE = Date.now();
await subnav().getByRole("link", { name: "Enrollment", exact: true }).click(); await settle();
await page.waitForTimeout(17000); // > one 15 s tick
const during = reqs.filter((r) => r.t >= tE);
const detail = during.filter((r) => r.p.startsWith(`/api/v1/agents/${alpha}/`));
const summary = during.map((r) => `${r.m} ${r.p.replace(alpha, "{alpha}")}`);
const counts = {}; for (const s of summary) counts[s] = (counts[s] ?? 0) + 1;
check("2c Enrollment poll fetches no expanded-row effective config (or commands)", detail.length === 0 && during.length > 0, JSON.stringify(counts));
await page.screenshot({ path: `${shots}/f2c-enroll.png` });
await browser.close();
console.log(`\n${out.length - fails}/${out.length} checks pass`);
process.exitCode = fails ? 1 : 0;

// Focus 4: version identity (footer + About show FILEARR_VERSION) and first
// paint in the right theme. For first paint the entry chunk is held (never
// answered), so the app cannot mount: what is on screen is exactly what
// theme-boot.js + CSS paint before the app. A first-rAF probe records the
// <html> class, color-scheme and body background, and whether #app had content.
// usage: FILEARR_PASSWORD=… EXPECT_VERSION=1.2.3 node f4-identity.mjs <base> <outdir>
import fs from "node:fs";
import { chromium, login, sleep } from "./lib.mjs";
const [base, outDir] = process.argv.slice(2);
const expect = process.env.EXPECT_VERSION ?? "1.2.3";
const out = { version: {}, firstPaint: [] };
const browser = await chromium.launch();
{
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, serviceWorkers: "block" });
  await login(ctx, base);
  const page = await ctx.newPage();
  await page.goto(`${base}/#/search`, { waitUntil: "load" });
  await sleep(2000);
  const footer = await page.evaluate(() => document.querySelector("footer")?.innerText ?? "");
  await page.goto(`${base}/#/about`);
  await sleep(2500);
  const about = await page.evaluate(() => document.querySelector("main")?.innerText ?? "");
  const api = await (await ctx.request.get(`${base}/api/v1/version`)).json();
  out.version = { expect, api: api.app_version, footer: footer.replace(/\s+/g, " ").slice(0, 200), footerHas: footer.includes(expect), aboutHas: about.includes(expect), aboutLines: about.split("\n").filter((l) => l.includes(expect)).slice(0, 5) };
  await page.screenshot({ path: `${outDir}/f4-about.png` });
  console.log("version", JSON.stringify(out.version));
  await ctx.close();
}
const probe = () => {
  window.__fp = null;
  requestAnimationFrame(() => {
    const r = document.documentElement;
    window.__fp = { dark: r.classList.contains("dark"), colorScheme: r.style.colorScheme, bodyBg: document.body ? getComputedStyle(document.body).backgroundColor : null, appChildren: document.getElementById("app")?.childElementCount ?? null, themeColor: [...document.querySelectorAll('meta[name="theme-color"]')].map((m) => m.content) };
  });
};
for (const [os, pref, want] of [["dark", "dark", true], ["dark", "system", true], ["light", "dark", true], ["dark", "light", false], ["light", "system", false]]) {
  const ctx = await browser.newContext({ viewport: { width: 800, height: 500 }, colorScheme: os, serviceWorkers: "block" });
  // Store the preference the way the app does (plain localStorage "theme").
  const seed = await ctx.newPage();
  await seed.route(/\/assets\/index-.*\.js$/, () => {}); // never mounts
  await seed.goto(`${base}/`, { waitUntil: "commit" });
  await seed.waitForFunction(() => !!document.body);
  await seed.evaluate((p) => localStorage.setItem("theme", p), pref);
  await seed.close();
  const page = await ctx.newPage();
  await page.addInitScript(probe);
  await page.route(/\/assets\/index-.*\.js$/, () => {}); // held: the app never mounts
  await page.goto(`${base}/#/search`, { waitUntil: "commit" }); // DOMContentLoaded waits on the held module
  await page.waitForFunction(() => window.__fp !== null, null, { timeout: 5000 });
  const fp = await page.evaluate(() => window.__fp);
  const shot = `${outDir}/f4-firstpaint-os${os}-pref${pref}.png`;
  await page.screenshot({ path: shot });
  const r = { os, pref, wantDark: want, ...fp, pass: fp.dark === want && fp.appChildren === 0, shot };
  out.firstPaint.push(r);
  console.log(`${r.pass ? "pass" : "FAIL"} os=${os} pref=${pref}`, JSON.stringify(fp));
  await ctx.close();
}
fs.writeFileSync(`${outDir}/f4.json`, JSON.stringify(out, null, 2));
await browser.close();

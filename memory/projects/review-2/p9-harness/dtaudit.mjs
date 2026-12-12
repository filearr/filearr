// DataTable audit: at 360 and 800 px, per route, list each kit DataTable
// (its overflow-x-auto table box), its column count, which view shows, and
// whether the table scrolls sideways inside its box.
import fs from "node:fs";
import { createRequire } from "node:module";
const { chromium } = createRequire(import.meta.url)("playwright");
const [base] = process.argv.slice(2);
const { SUBROUTES } = await import("/home/user/filearr/frontend/src/lib/routes.ts");
const src = fs.readFileSync("/home/user/filearr/frontend/src/lib/routes.ts", "utf8");
const pages = [...src.match(/const PAGE_LABELS[^{]*\{([\s\S]*?)\n\};/)[1].matchAll(/^\s*"?([a-z-]+)"?:/gm)].map((m) => m[1]);
const targets = pages.flatMap((p) => SUBROUTES[p] ? SUBROUTES[p].map((s) => `${p}/${s}`) : [p === "browse" ? "browse/lib1/" : p]);
const b = await chromium.launch();
for (const w of [360, 800]) {
  const p = await (await b.newContext({ viewport: { width: w, height: 900 } })).newPage();
  for (const t of targets) {
    await p.goto(`${base}/#/${t}`); await p.waitForLoadState("networkidle"); await p.waitForTimeout(300);
    const rows = await p.evaluate(() => [...document.querySelectorAll("main div.overflow-x-auto.rounded-control > table")].map((tb) => {
      const box = tb.parentElement; const cap = tb.querySelector("caption")?.textContent?.trim();
      const shown = getComputedStyle(box).display !== "none";
      return `${cap?.slice(0, 40)} cols=${tb.querySelectorAll("thead th").length} ${shown ? `TABLE sw=${box.scrollWidth} cw=${box.clientWidth}${box.scrollWidth > box.clientWidth ? " SCROLLS" : ""}` : "cards"}`;
    }));
    for (const r of rows) console.log(w, t, r);
  }
}
await b.close();

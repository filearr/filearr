// Fix wave I3: every page of the bundled manual (/docs/) under its CSP, both
// colour schemes. Records CSP violations (console "Refused to…" and
// securitypolicyviolation events), page errors, every non-same-origin request
// (and how it ended), mermaid blocks and whether each became an <svg>, and the
// repo widget (mkdocs-material's api.github.com fetch). Diagrams render in a
// closed shadow root; an init script keeps a reference to count their SVGs. Also follows an
// instant-navigation link into a mermaid page (navigation.instant).
// usage: node docs-csp.mjs <base> <site dir (for the page list)> <out.json>
import fs from "node:fs";
import path from "node:path";
import { chromium, cspCollector, sleep } from "./lib.mjs";

const [base, siteDir, outFile] = process.argv.slice(2);
const pages = [];
(function walk(d) {
  for (const e of fs.readdirSync(d, { withFileTypes: true })) {
    const p = path.join(d, e.name);
    if (e.isDirectory()) walk(p);
    else if (e.name === "index.html") pages.push("/docs/" + path.relative(siteDir, d).replace(/\\/g, "/") + (d === siteDir ? "" : "/"));
  }
})(siteDir);
pages.sort();
const browser = await chromium.launch();
const out = { pages: [], instant: [] };
let totalViolations = 0;

// mkdocs-material renders each diagram into a CLOSED shadow root on the
// .mermaid host, so the SVG is not reachable from the document: keep a
// reference to every shadow root (mode unchanged) to count the SVGs.
const shadowSpy = () => {
  window.__shadows = [];
  const orig = Element.prototype.attachShadow;
  Element.prototype.attachShadow = function (init) {
    const root = orig.call(this, init);
    window.__shadows.push([this, root]);
    return root;
  };
};

async function probe(page) {
  return page.evaluate(() => ({
    mermaidBlocks: document.querySelectorAll("[class*=mermaid]").length,
    mermaidSvgs: (window.__shadows ?? []).filter(([host, root]) => host.isConnected && /mermaid/.test(host.className) && root.querySelector("svg")).length,
    rawSourceVisible: /^\s*(flowchart|sequenceDiagram|graph) /m.test(document.body.innerText),
    globalMermaid: typeof window.mermaid,
    repoFacts: document.querySelector(".md-source__facts")?.textContent?.trim() ?? null,
    csp: (window.__csp ?? []).map((v) => `${v.dir} ${v.blocked}`),
  }));
}

for (const scheme of ["light", "dark"]) {
  const ctx = await browser.newContext({ colorScheme: scheme, viewport: { width: 1280, height: 900 } });
  await ctx.addInitScript(cspCollector);
  await ctx.addInitScript(shadowSpy);
  for (const p of pages) {
    const page = await ctx.newPage();
    const consoleCsp = [];
    const errors = [];
    const external = [];
    page.on("console", (m) => { if (/Content Security Policy|Refused to/.test(m.text())) consoleCsp.push(m.text().slice(0, 200)); });
    page.on("pageerror", (e) => errors.push(String(e).slice(0, 200)));
    page.on("requestfinished", async (r) => { if (!r.url().startsWith(base)) external.push(`${(await r.response())?.status()} ${r.url()}`); });
    page.on("requestfailed", (r) => { if (!r.url().startsWith(base)) external.push(`FAIL(${r.failure()?.errorText}) ${r.url()}`); });
    await page.goto(base + p, { waitUntil: "load" });
    await sleep(p === "/docs/" || /agents/.test(p) ? 3000 : 1200);
    const r = { scheme, page: p, ...(await probe(page)), consoleCsp, errors, external };
    totalViolations += r.csp.length + consoleCsp.length;
    if (r.mermaidBlocks) await page.locator("[class*=mermaid]").first().screenshot({ path: outFile.replace(/\.json$/, `-${scheme}-${p.replace(/\W+/g, "_")}mermaid.png`) }).catch(() => {});
    out.pages.push(r);
    console.log(JSON.stringify({ scheme, page: p, svg: `${r.mermaidSvgs}/${r.mermaidBlocks}`, csp: r.csp.length + consoleCsp.length, errors: errors.length, external }));
    await page.close();
  }
  // instant navigation: start on a page without diagrams, follow the nav link
  const page = await ctx.newPage();
  const consoleCsp = [];
  page.on("console", (m) => { if (/Content Security Policy|Refused to/.test(m.text())) consoleCsp.push(m.text().slice(0, 200)); });
  await page.goto(`${base}/docs/setup/`, { waitUntil: "load" });
  await sleep(1000);
  await page.locator('nav a[href$="agents/"]').first().click();
  await sleep(3000);
  const r = { scheme, from: "/docs/setup/", to: page.url(), ...(await probe(page)), consoleCsp };
  totalViolations += r.csp.length + consoleCsp.length;
  out.instant.push(r);
  console.log("instant", JSON.stringify(r));
  await ctx.close();
}
out.totalViolations = totalViolations;
out.pageCount = pages.length;
fs.writeFileSync(outFile, JSON.stringify(out, null, 2));
console.log("TOTAL pages", pages.length, "x2 schemes; CSP violations", totalViolations);
await browser.close();

// Extra for focus 2: does the bundled manual (/docs/) render its mermaid
// diagrams and repo widget under the docs CSP? Records violations, the
// .mermaid blocks and whether each became an <svg>.
// usage: node docs-mermaid.mjs <base> <page path, e.g. /docs/> <shot.png>
import { chromium, cspCollector, sleep } from "./lib.mjs";
const [base, path, shot] = process.argv.slice(2);
const browser = await chromium.launch();
const page = await browser.newPage();
await page.addInitScript(cspCollector);
await page.goto(base + path, { waitUntil: "load" });
await sleep(3000);
const r = await page.evaluate(() => ({ mermaidPre: document.querySelectorAll("pre.mermaid").length, mermaidAny: document.querySelectorAll("[class*=mermaid]").length, svgInMermaid: document.querySelectorAll("[class*=mermaid] svg").length, flowchartTextVisible: /flowchart TB/.test(document.body.innerText), csp: window.__csp?.map((v) => v.dir + " " + v.blocked) }));
await page.locator("[class*=mermaid]").first().scrollIntoViewIfNeeded().catch(() => {});
await page.screenshot({ path: shot });
console.log(JSON.stringify(r));
await browser.close();

// Fails when the console grows past a limit (gzip, run after `npm run build`), or when
// the service worker no longer keeps the files the first page needs.
// Raise a number on purpose, in the change that needs it, not to make CI pass.
import { readFileSync, readdirSync } from "node:fs";
import { gzipSync } from "node:zlib";

const LIMITS = {
  // Everything index.html loads before the first page can render.
  start: 68_000,
  // The largest single page chunk after that.
  page: 50_000,
};

const dist = new URL("../dist/", import.meta.url);
const size = (path) => gzipSync(readFileSync(new URL(path, dist))).length;

const html = readFileSync(new URL("index.html", dist), "utf8");
const first = [...html.matchAll(/(?:src|href)="\/(assets\/[^"]+)"/g)].map((m) => m[1]);
const start = first.reduce((n, f) => n + size(f), 0);

const rest = readdirSync(new URL("assets/", dist))
  .filter((f) => f.endsWith(".js") && !first.includes(`assets/${f}`))
  .map((f) => ({ f, n: size(`assets/${f}`) }))
  .sort((a, b) => b.n - a.n);

console.log(`start: ${start} of ${LIMITS.start} bytes (${first.length} files)`);
console.log(`largest page chunk: ${rest[0].n} of ${LIMITS.page} bytes (${rest[0].f})`);
if (start > LIMITS.start || rest[0].n > LIMITS.page) {
  console.error("Over the bundle budget (scripts/bundle-budget.mjs).");
  process.exit(1);
}

// The build only warns when its file search finds nothing. The installed app would then
// ask the service worker for an index.html it never stored.
const worker = readFileSync(new URL("sw.js", dist), "utf8");
const lost = ["index.html", ...first].filter((f) => !worker.includes(`url:"${f}"`));
if (lost.length > 0) {
  console.error(`Not in the service worker's file list (dist/sw.js): ${lost.join(", ")}`);
  process.exit(1);
}

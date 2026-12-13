// P10 acceptance harness — shared helpers. Credentials come only from the env:
// FILEARR_PASSWORD (admin) or FILEARR_PASSWORD_<USER>. Nothing is stored here.
import fs from "node:fs";
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
export const { chromium } = require("playwright");

export const ROUTES_TS = process.env.ROUTES_TS ?? "/home/user/filearr/frontend/src/lib/routes.ts";

/** Every route and sub, as `page` or `page/sub` hash targets (same derivation as
 *  the P9 sweep). Needs node --experimental-strip-types for the routes.ts import. */
export async function targets() {
  const src = fs.readFileSync(ROUTES_TS, "utf8");
  const labels = src.match(/const PAGE_LABELS[^{]*\{([\s\S]*?)\n\};/)[1];
  const pages = [...labels.matchAll(/^\s*"?([a-z-]+)"?:/gm)].map((m) => m[1]);
  const { SUBROUTES } = await import(ROUTES_TS);
  const out = [];
  for (const p of pages) {
    if (SUBROUTES[p]) for (const s of SUBROUTES[p]) out.push(`${p}/${s}`);
    else if (p === "browse") out.push(process.env.BROWSE ?? "browse/lib1/");
    else out.push(p);
  }
  return out;
}

export function password(user = "admin") {
  const p = process.env[`FILEARR_PASSWORD_${user.toUpperCase()}`] ?? (user === "admin" ? process.env.FILEARR_PASSWORD : undefined);
  if (!p) throw new Error(`set FILEARR_PASSWORD (admin) or FILEARR_PASSWORD_${user.toUpperCase()}`);
  return p;
}

/** Sign a browser context in through the API (the session cookie lands in the
 *  context's jar). One login per context: session cookies rotate. */
export async function login(ctx, base, user = "admin") {
  const r = await ctx.request.post(`${base}/api/v1/auth/login`, {
    data: { username: user, password: password(user) },
    headers: { Origin: base },
  });
  if (!r.ok()) throw new Error(`login ${user}: ${r.status()} ${await r.text()}`);
}

/** Init script: collect securitypolicyviolation events from document start. */
export const cspCollector = () => {
  window.__csp = [];
  document.addEventListener("securitypolicyviolation", (e) => {
    window.__csp.push({ dir: e.effectiveDirective, blocked: e.blockedURI, src: e.sourceFile, line: e.lineNumber, disposition: e.disposition });
  });
};

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

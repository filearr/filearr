// Task 11: sign in against a live stack and save a Playwright storageState.
// The password is read from the environment, never from this file.
// usage: FILEARR_PASSWORD=… node login.mjs <baseUrl> <username> <state.json>
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const [base, username, out] = process.argv.slice(2);
const password = process.env.FILEARR_PASSWORD;
if (!password) throw new Error("set FILEARR_PASSWORD");
const browser = await chromium.launch();
const ctx = await browser.newContext({ serviceWorkers: "block" });
const r = await ctx.request.post(`${base}/api/v1/auth/login`, { data: { username, password }, headers: { Origin: base } });
if (!r.ok()) throw new Error(`login ${username}: ${r.status()} ${await r.text()}`);
const me = await ctx.request.get(`${base}/api/v1/auth/me`);
console.log(username, r.status(), (await me.json()).global_role);
await ctx.storageState({ path: out });
await browser.close();

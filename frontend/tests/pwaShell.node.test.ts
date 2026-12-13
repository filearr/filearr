// Precache only the shell (P10 ruling 7): index.html, what it loads (entry
// chunk, its modulepreloads, the CSS), root files (icons, manifest,
// theme-boot.js) and the always-loaded SW registration chunks. Every other
// /assets/* chunk is left to the CacheFirst runtime route.

import assert from "node:assert/strict";
import { test } from "node:test";

import { shellAssetUrls, shellOnly } from "../pwa/shell.ts";

const HTML = `<!doctype html><html><head>
<script src="/theme-boot.js"></script>
<script type="module" crossorigin src="/assets/index-AAA.js"></script>
<link rel="modulepreload" crossorigin href="/assets/Button-BBB.js">
<link rel="modulepreload" crossorigin href="/assets/api-CCC.js">
<link rel="stylesheet" crossorigin href="/assets/index-DDD.css">
<link rel="manifest" href="/manifest.webmanifest"></head><body></body></html>`;

const e = (url: string, size = 1000) => ({ url, size, revision: null });

test("shellAssetUrls: every /assets/ file index.html references, without the leading slash", () => {
  assert.deepEqual(
    [...shellAssetUrls(HTML)].sort(),
    ["assets/Button-BBB.js", "assets/api-CCC.js", "assets/index-AAA.js", "assets/index-DDD.css"],
  );
});

test("shellOnly keeps the shell and root files, drops lazy chunks", () => {
  const entries = [
    e("index.html"),
    e("theme-boot.js"),
    e("manifest.webmanifest"),
    e("icon-192.png"),
    e("assets/index-AAA.js"),
    e("assets/Button-BBB.js"),
    e("assets/api-CCC.js"),
    e("assets/index-DDD.css"),
    e("assets/swUpdate.svelte-III.js"),
    e("assets/workbox-window.prod.es5-EEE.js"),
    e("assets/AgentsPage-FFF.js"),
    e("assets/AdminPage-GGG.js"),
    e("assets/SearchPage-HHH.css"),
  ];
  const { manifest, warnings } = shellOnly(entries, HTML);
  assert.deepEqual(warnings, []);
  assert.deepEqual(
    manifest.map((m) => m.url),
    [
      "index.html",
      "theme-boot.js",
      "manifest.webmanifest",
      "icon-192.png",
      "assets/index-AAA.js",
      "assets/Button-BBB.js",
      "assets/api-CCC.js",
      "assets/index-DDD.css",
      "assets/swUpdate.svelte-III.js",
      "assets/workbox-window.prod.es5-EEE.js",
    ],
  );
});

test("shellOnly: no entry script found -> keep everything and warn (never an empty shell)", () => {
  const entries = [e("index.html"), e("assets/AgentsPage-FFF.js")];
  const { manifest, warnings } = shellOnly(entries, "<html></html>");
  assert.equal(manifest.length, 2);
  assert.equal(warnings.length, 1);
});

test("shellOnly ignores external and non-asset references", () => {
  const html = `<script type="module" src="/assets/index-AAA.js"></script><link href="https://x.test/assets/evil.js"><link href="/assets/../sw.js">`;
  assert.deepEqual([...shellAssetUrls(html)], ["assets/index-AAA.js"]);
});

test("shellOnly warns when the shell holds only the entry chunk (modulepreload links missing)", () => {
  const html = `<script type="module" src="/assets/index-AAA.js"></script><link rel="stylesheet" href="/assets/index-DDD.css">`;
  const entries = [e("index.html"), e("assets/index-AAA.js"), e("assets/index-DDD.css"), e("assets/Button-BBB.js")];
  const { manifest, warnings } = shellOnly(entries, html);
  assert.deepEqual(manifest.map((m) => m.url), ["index.html", "assets/index-AAA.js", "assets/index-DDD.css"]);
  assert.equal(warnings.length, 1);
  assert.match(warnings[0], /modulePreload/);
});

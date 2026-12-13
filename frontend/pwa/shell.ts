// Precache only the app shell (P10 ruling 7). Runs at build time as a Workbox
// `manifestTransforms` step (vite.config.ts); pure so the Node tests cover it.
//
// The shell is whatever the built index.html loads up front: the entry chunk,
// the modulepreloads Vite emits for its static import graph, and the CSS. Read
// from the HTML Vite actually wrote, so no hashed name is hard-coded and a new
// static import joins the shell by itself. Root files (index.html, icons, the
// manifest, theme-boot.js) always stay. The SW registration chunks
// (src/lib/swUpdate.svelte.ts and workbox-window) are imported dynamically but
// on every load, so they stay too.
// Every other /assets/* chunk is left to the CacheFirst runtime route.

export type Entry = { url: string; size: number; revision?: string | null };

const ALWAYS = [/^assets\/swUpdate\.svelte-[^/]+\.js$/, /^assets\/workbox-window\.[^/]+\.js$/];

/** The `/assets/` files index.html references (`src`/`href`), as precache
 *  URLs (no leading slash). External URLs and anything with `..` are ignored. */
export function shellAssetUrls(html: string): Set<string> {
  const out = new Set<string>();
  for (const m of html.matchAll(/\b(?:src|href)="\/(assets\/[^"?#]+)"/g)) {
    if (!m[1].includes("..")) out.add(m[1]);
  }
  return out;
}

export function shellOnly<E extends Entry>(entries: E[], html: string): { manifest: E[]; warnings: string[] } {
  const shell = shellAssetUrls(html);
  if (![...shell].some((u) => u.endsWith(".js"))) {
    // Never ship an SW that precaches index.html but not its entry chunk.
    return { manifest: entries, warnings: ["pwa/shell: no entry script in index.html; precaching everything"] };
  }
  const manifest = entries.filter(
    (e) => !e.url.startsWith("assets/") || shell.has(e.url) || ALWAYS.some((re) => re.test(e.url)),
  );
  // The entry's static imports are found through Vite's modulepreload links.
  // A shell of one JS file means those links are gone (build.modulePreload
  // disabled), so its imports would be fetched, not precached.
  const warnings =
    [...shell].filter((u) => u.endsWith(".js")).length === 1
      ? ["pwa/shell: only the entry chunk is in the shell; are modulepreload links off (build.modulePreload)?"]
      : [];
  return { manifest, warnings };
}

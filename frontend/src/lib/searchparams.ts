// P3-T7 — deep-linkable search state <-> URL hash query.
//
// The SearchPage reflects its current flat /search params into the location hash
// as `#/search?<querystring>` so a search is bookmarkable / shareable and
// survives a refresh, and so browser back/forward walks the search history. This
// module is PURE (no DOM, no Svelte) so it is trivially testable and reused by
// both the reflect (write) and restore (read) paths.
//
// The param vocabulary is intentionally the SAME flat record the backend accepts
// (type/q/extension/size_gte/…): a saved search stores exactly this record, and
// replaying it (apply -> buildParams -> /search) hits the engine identically.

export const SEARCH_ROUTE = "#/search";

/** Serialise a flat params record into a `#/search?...` hash.
 *  Empty / null values are dropped; keys are sorted for a stable, diff-friendly,
 *  deep-linkable URL (two equal states always encode to the same string). */
export function encodeSearchHash(params: Record<string, string>): string {
  const qs = new URLSearchParams(
    Object.entries(params).filter(([, v]) => v !== "" && v != null),
  );
  qs.sort();
  const s = qs.toString();
  return s ? `${SEARCH_ROUTE}?${s}` : SEARCH_ROUTE;
}

/** True when `hash` addresses the search route (with or without a query). The
 *  bare/empty hash and `#/` count as search (the app's default route). */
export function isSearchHash(hash: string): boolean {
  const qi = hash.indexOf("?");
  const prefix = qi === -1 ? hash : hash.slice(0, qi);
  return (
    prefix === SEARCH_ROUTE || prefix === "" || prefix === "#" || prefix === "#/"
  );
}

/** Parse the query part of a `#/search?...` hash back into a flat params record.
 *  Returns `{}` for a non-search hash or a search hash with no query. A repeated
 *  key (`a=1&a=2`, the API's own list style) joins into one comma value `"1,2"`:
 *  the page and saved searches carry lists comma-joined (ruling 3, A31). */
export function parseSearchHash(hash: string): Record<string, string> {
  if (!isSearchHash(hash)) return {};
  const qi = hash.indexOf("?");
  if (qi === -1) return {};
  // A Map, not an object literal: URL keys such as `toString`, `constructor` or
  // `__proto__` must be plain keys, never Object.prototype members.
  // Object.fromEntries defines each as an own property (even `__proto__`).
  const out = new Map<string, string>();
  for (const [k, v] of new URLSearchParams(hash.slice(qi + 1))) {
    const prev = out.get(k);
    out.set(k, prev === undefined ? v : `${prev},${v}`);
  }
  return Object.fromEntries(out);
}

/** Every flat param the Search page / `/search` understands in a hash or saved
 *  search (the vocabulary applyParamsPure accepts, plus the display-only `view`).
 *  Anything that hands params to Search (the Filter builder) must stay inside
 *  this list — tests/filterBuilder.node.test.ts enforces it. */
export const SEARCH_PARAM_NAMES: readonly string[] = [
  "q",
  "hash",
  "extension",
  "file_category",
  "file_group",
  "library",
  "principal",
  "tags",
  "share_mismatch",
  "include_sidecars",
  "world_readable",
  "exposure",
  "search_in",
  "sort",
  "view",
  "semantic",
  "size_gte",
  "size_lte",
  "mtime_gte",
  "mtime_lte",
  "geo_top_lat",
  "geo_right_lng",
  "geo_bottom_lat",
  "geo_left_lng",
];

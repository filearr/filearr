// Agents → Fleet server sort (P9 T5, ruling 7). The fleet table is offset-paged,
// so it sorts on the server (`GET /agents?sort=…&order=…`), and the sort lives in
// the hash query — `#/agents/fleet?sort=last_seen&order=desc` — so a reload or a
// shared link keeps it. DOM-free so tests/agentsSort.node.test.ts runs it on Node.

import type { AgentSortKey } from "./api";
import type { SortDir, SortState } from "./ui/sort.ts";

/** Sortable fleet columns, keyed by the server's whitelist names. `created_at`
 *  is the server's default (newest first) and has no column, so it is not a
 *  client key: a hash naming it falls back to that same default. */
export const AGENT_SORT_KEYS: readonly AgentSortKey[] = ["name", "hostname", "platform", "status", "last_seen", "version"];

const isKey = (k: string | null): k is AgentSortKey =>
  k !== null && (AGENT_SORT_KEYS as readonly string[]).includes(k);

function splitHash(hash: string): { path: string; params: URLSearchParams } {
  const i = hash.indexOf("?");
  return i === -1
    ? { path: hash, params: new URLSearchParams() }
    : { path: hash.slice(0, i), params: new URLSearchParams(hash.slice(i + 1)) };
}

/** The sort a hash asks for. An unknown or missing `sort` is the default order
 *  (null); a known key with a missing or unknown `order` sorts ascending. */
export function parseAgentsSort(hash: string): SortState {
  const { params } = splitHash(hash);
  const key = params.get("sort");
  if (!isKey(key)) return null;
  return { key, dir: params.get("order") === "desc" ? "desc" : "asc" };
}

/** `hash` with its `sort`/`order` replaced by `sort` (dropped for null); the
 *  route and any other query params are kept. */
export function withAgentsSort(hash: string, sort: SortState): string {
  const { path, params } = splitHash(hash);
  params.delete("sort");
  params.delete("order");
  if (sort !== null) {
    params.set("sort", sort.key);
    params.set("order", sort.dir);
  }
  const q = params.toString();
  return q ? `${path}?${q}` : path;
}

/** `listAgents`' sort arguments ({} for the default order). Only whitelisted
 *  values reach the request, so it never earns a 422. */
export function agentsSortArgs(sort: SortState): { sort?: AgentSortKey; order?: SortDir } {
  if (sort === null || !isKey(sort.key)) return {};
  return { sort: sort.key, order: sort.dir === "desc" ? "desc" : "asc" };
}

/** Two sorts are the same order. */
export function sameSort(a: SortState, b: SortState): boolean {
  return a === b || (a !== null && b !== null && a.key === b.key && a.dir === b.dir);
}

/** Showing Fleet (P10 ruling 15). A hash that names a `sort` decides the
 *  order (an unknown one is the default). A hash with no `sort` at all — a
 *  SubNav round trip lands on bare `#/agents/fleet` — keeps the `held` sort,
 *  and `writeHash` is the hash to put back with `history.replaceState`
 *  (never a push) so a reload or a copied link still has it; null when the
 *  hash needs no change. */
export function reconcileFleetSort(
  hash: string,
  held: SortState,
): { sort: SortState; writeHash: string | null } {
  if (splitHash(hash).params.has("sort") || held === null) {
    return { sort: parseAgentsSort(hash), writeHash: null };
  }
  return { sort: held, writeHash: withAgentsSort(hash, held) };
}

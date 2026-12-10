// API-key / role scopes (P8 I9). The server stores and checks scopes with the
// implication admin ⇒ write ⇒ read (security.expand_scopes, at mint and in the
// verifier), so the pickers hold the EXPANDED set: ticking write ticks and
// locks read, ticking admin ticks and locks both. DOM-free, Node-tested
// (tests/keyScopes.node.test.ts).

export const KEY_SCOPES = ["read", "write", "admin"] as const;
export type Scope = (typeof KEY_SCOPES)[number];

/** The scopes plus everything they imply, in canonical order; unknown dropped. */
export function expand(scopes: readonly string[]): Scope[] {
  const set = new Set(scopes);
  if (set.has("admin")) set.add("write");
  if (set.has("write")) set.add("read");
  return KEY_SCOPES.filter((s) => set.has(s));
}

/** The selected higher scope that implies `scope` (its box is locked), or null. */
export function impliedBy(scope: string, selected: readonly string[]): Scope | null {
  if (scope === "read") {
    if (selected.includes("admin")) return "admin";
    if (selected.includes("write")) return "write";
  }
  if (scope === "write" && selected.includes("admin")) return "admin";
  return null;
}

/** Tick/untick one scope. An implied scope cannot be unticked (no-op). */
export function toggleScope(selected: readonly string[], scope: Scope, on: boolean): Scope[] {
  const current = expand(selected);
  if (on) return expand([...current, scope]);
  if (impliedBy(scope, current)) return current;
  return expand(current.filter((s) => s !== scope));
}

// LLM-key path scope (P8 M10): a folder under a library root → the ltree the
// scanner stores on items.path_scope (backend rbac.path_to_ltree):
// `lib_<uuid hex>` then one label per rel_path segment, where [a-z0-9] pass
// through and every other character becomes `_<hex>` per UTF-8 byte. Segments
// whose encoding exceeds 200 chars are blake2b-hashed server-side; there is no
// blake2b in the browser, so those are refused here rather than guessed.
// DOM-free, Node-tested (tests/ltreeScope.node.test.ts) against backend vectors.

import { relPathUnder } from "./pathlinks.ts";

const LABEL_MAX_ENCODED = 200; // rbac.LTREE_LABEL_MAX_ENCODED
const PASSTHROUGH = /^[a-z0-9]$/;
const utf8 = new TextEncoder();

export function libraryLabel(libraryId: string): string | null {
  const hex = libraryId.replace(/-/g, "").toLowerCase();
  return /^[0-9a-f]{32}$/.test(hex) ? `lib_${hex}` : null;
}

/** One path segment → its label, or null when the backend would hash it. */
export function encodeLabel(segment: string): string | null {
  if (segment === "") return "_";
  let out = "";
  for (const ch of segment) {
    if (PASSTHROUGH.test(ch)) out += ch;
    else for (const b of utf8.encode(ch)) out += `_${b.toString(16).padStart(2, "0")}`;
  }
  return out.length > LABEL_MAX_ENCODED ? null : out;
}

/** The scope for `relPath` (slashes trimmed; "" = the whole library). */
export function scopeFor(libraryId: string, relPath: string): { scope?: string; error?: string } {
  const lib = libraryLabel(libraryId);
  if (!lib) return { error: "That library id is not a UUID." };
  const rel = relPath.replace(/^\/+|\/+$/g, "");
  if (!rel) return { scope: lib };
  const labels: string[] = [];
  for (const seg of rel.split("/")) {
    const label = encodeLabel(seg);
    if (label === null) {
      return { error: `The folder name "${seg.slice(0, 40)}…" is too long to encode here; type the scope by hand.` };
    }
    labels.push(label);
  }
  return { scope: [lib, ...labels].join(".") };
}

/** A picked absolute folder → its path relative to `root`, or null if outside. */
export function relFromPicked(root: string, abs: string): string | null {
  return relPathUnder(root, abs);
}

/** Dotted ltree labels ([A-Za-z0-9_-], Postgres ≥16). */
export function isLtree(s: string): boolean {
  return /^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*$/.test(s);
}

/** Shown for a segment the backend hashed (not reversible by design). */
export const HASHED_SEGMENT = "(long name)";

/** One label → its segment (inverse of encodeLabel); hashed labels (`h__…`) and
 *  anything malformed come back as HASHED_SEGMENT / the raw label. */
export function decodeLabel(label: string): string {
  if (label === "_") return "";
  if (label.startsWith("h__")) return HASHED_SEGMENT;
  const bytes: number[] = [];
  let out = "";
  const flush = () => {
    if (bytes.length) out += new TextDecoder().decode(new Uint8Array(bytes));
    bytes.length = 0;
  };
  for (let i = 0; i < label.length; ) {
    if (label[i] === "_" && /^[0-9a-f]{2}$/.test(label.slice(i + 1, i + 3))) {
      bytes.push(parseInt(label.slice(i + 1, i + 3), 16));
      i += 3;
    } else {
      flush();
      out += label[i];
      i += 1;
    }
  }
  flush();
  return out;
}

/** A stored scope → the library id (hex, no dashes) and the folder path; null
 *  when it is not a `lib_<hex>[.label…]` ltree. */
export function decodeScope(scope: string): { libraryHex: string; relPath: string } | null {
  const [head, ...rest] = (scope ?? "").split(".");
  const m = /^lib_([0-9a-f]{32})$/.exec(head ?? "");
  if (!m) return null;
  return { libraryHex: m[1], relPath: rest.map(decodeLabel).join("/") };
}

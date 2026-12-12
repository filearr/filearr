// UI-T12 — pure link/display-path builders for a library's user-facing network
// location (`share_prefix`) plus a rel_path. NO DOM, NO fetch: trivially
// reviewable and unit-testable. See help.ts `share_prefix` for the three
// supported prefix formats.
//
// HONESTY: the `file://` URLs produced here are commonly BLOCKED by browsers
// (Chrome/Edge silently refuse to navigate to file:// from an http(s) page).
// Every open-location affordance in the UI therefore pairs the link with a
// copy-to-clipboard button of the display path — never assume the link works.

import { deriveUncFromUrl, formatShare, shareLocation, type ShareLocation } from "./osFormat.ts";

export type PrefixKind = "unc" | "url" | "posix" | "unknown";

/** Schemes a dynamic href may carry: web plus the network-share family. */
export const SAFE_SCHEMES = ["http", "https", "smb", "sftp", "ftp", "ftps", "nfs", "webdav", "webdavs", "file"];

/**
 * Gate for every dynamic `href` (D9/M26): returns `value` only when it is a URL
 * whose scheme is allowed (default SAFE_SCHEMES, case-insensitive) or an
 * absolute path (`/…`) / UNC (`\\…`); otherwise null and the caller renders
 * plain text. `javascript:`, `data:`, `vbscript:` and friends never pass —
 * including with leading whitespace/control chars, which browsers ignore.
 */
export function safeHref(value: unknown, opts: { schemes?: string[] } = {}): string | null {
  if (typeof value !== "string") return null;
  // Strip what the URL parser strips (leading C0/space, tab/CR/LF anywhere),
  // so the check sees what the browser does.
  const v = value.replace(/[\t\n\r]/g, "").replace(/^[\u0000-\u0020]+/, "");
  if (!v) return null;
  const allowed = (opts.schemes ?? SAFE_SCHEMES).map((s) => s.toLowerCase());
  // UNC opens as file:, so it passes only where file is allowed.
  if (v.startsWith("\\\\")) return allowed.includes("file") ? value : null;
  // Absolute path, but not `//host` or `/\host` (protocol-relative to a browser).
  if (v.startsWith("/")) return /^\/[\/\\]/.test(v) ? null : value;
  let url: URL;
  try {
    url = new URL(v);
  } catch {
    return null;
  }
  const scheme = url.protocol.replace(/:$/, "").toLowerCase();
  return allowed.includes(scheme) ? value : null;
}

/** Classify a share_prefix into one of the handled shapes. */
export function classifyPrefix(prefix: string): PrefixKind {
  if (!prefix) return "unknown";
  if (prefix.startsWith("\\\\")) return "unc"; // \\host\share
  // smb://, ftp://, file:// — a scheme outside SAFE_SCHEMES (javascript://x) is unknown.
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(prefix)) return safeHref(prefix) ? "url" : "unknown";
  if (prefix.startsWith("/")) return "posix"; // /Volumes/media
  return "unknown";
}

/** Split a posix rel_path into segments, dropping empties. */
export function relSegments(relPath: string): string[] {
  return (relPath ?? "").split("/").filter(Boolean);
}

/** URL-encode each path segment (spaces, #, %, …) and rejoin with '/'. */
function encodeSegments(relPath: string): string {
  return relSegments(relPath).map(encodeURIComponent).join("/");
}

/**
 * Build an openable URL from a share_prefix + rel_path. Rules:
 *   - UNC `\\host\share` → `file://host/share/<encoded rel>`
 *   - URL scheme `smb://…` (or ftp/nfs/file) → prefix + '/' + `<encoded rel>`
 *   - absolute posix `/Volumes/media` → `file:///Volumes/media/<encoded rel>`
 *   - anything else → "" (no open affordance)
 * Returns "" when a URL cannot be safely built (caller hides the link).
 */
export function buildOpenUrl(prefix: string | null | undefined, relPath = ""): string {
  if (!prefix) return "";
  const kind = classifyPrefix(prefix);
  const rel = encodeSegments(relPath);
  if (kind === "unc") {
    // Drop the leading \\, normalise the rest to '/', encode host + share parts.
    const body = prefix
      .slice(2)
      .replace(/\\/g, "/")
      .split("/")
      .filter(Boolean)
      .map(encodeURIComponent)
      .join("/");
    return `file://${body}${rel ? "/" + rel : ""}`;
  }
  if (kind === "url") {
    const base = prefix.replace(/\/+$/, "");
    return rel ? `${base}/${rel}` : base;
  }
  if (kind === "posix") {
    const body = prefix
      .replace(/\/+$/, "")
      .split("/")
      .map(encodeURIComponent)
      .join("/"); // leading '' preserved → `/Volumes/media`
    return `file://${body}${rel ? "/" + rel : ""}`;
  }
  return "";
}

/**
 * Build a human-facing display path (for showing + copy-to-clipboard) from a
 * share_prefix + rel_path, using NATIVE separators: backslashes for a UNC
 * prefix, forward slashes otherwise. NOT URL-encoded (this is what a person
 * pastes into a file manager). Empty prefix → the rel_path unchanged.
 */
export function buildDisplayPath(prefix: string | null | undefined, relPath = ""): string {
  if (!prefix) return relPath;
  if (classifyPrefix(prefix) === "unc") {
    const base = prefix.replace(/\\+$/, "");
    const rel = relSegments(relPath).join("\\");
    return rel ? `${base}\\${rel}` : base;
  }
  const base = prefix.replace(/\/+$/, "");
  const rel = relSegments(relPath).join("/");
  return rel ? `${base}/${rel}` : base;
}

/**
 * `path` relative to `root`, segment-safe, or null when `path` is not inside
 * `root`. `/media2/x` is NOT under `/media`; the root itself is "" ; trailing
 * and doubled separators are ignored; `\\` is read as `/` (Windows-style
 * roots), and a drive-letter root (`C:\Media`) compares case-insensitively.
 * `..` segments anywhere make the answer null (never guess about traversal).
 */
export function relPathUnder(root: string, path: string): string | null {
  const split = (v: string) => (v ?? "").replace(/\\/g, "/").split("/").filter((s) => s && s !== ".");
  const r = split(root);
  const p = split(path);
  if (r.includes("..") || p.includes("..")) return null;
  const fold = /^[A-Za-z]:$/.test(r[0] ?? "");
  const same = (a: string, b: string) => (fold ? a.toLowerCase() === b.toLowerCase() : a === b);
  if (p.length < r.length) return null;
  for (let i = 0; i < r.length; i++) if (!same(r[i], p[i])) return null;
  return p.slice(r.length).join("/");
}

// ---- A24/A25 (ruling 12): the ONE copy-path resolver ------------------------

/** The library fields the resolver reads (a `Library` from /libraries fits). */
export interface PathLibrary {
  share_prefix_effective?: string | null;
  share_unc_effective?: string | null;
  native_prefix?: string | null;
}

/** An item record, a search hit or a copy row: every field optional, untyped. */
export type PathSubject = Record<string, unknown>;

const s = (v: unknown): string | null => (typeof v === "string" && v ? v : null);

/** native_prefix + rel_path exactly as the backend joins it (`_with_native_path`):
 *  a backslash separator whenever the prefix holds one (drive letter, UNC). */
export function joinNative(prefix: string, relPath: string): string {
  const sep = prefix.includes("\\") ? "\\" : "/";
  let base = prefix;
  while (base.endsWith(sep)) base = base.slice(0, -1);
  return base + sep + (relPath ?? "").split("/").join(sep);
}

/** Both OS spellings of one location, from a single url-ish or UNC string. */
function locationOf(value: string): ShareLocation {
  if (value.startsWith("\\\\")) return shareLocation(value, null);
  return { url: value, unc: deriveUncFromUrl(value) };
}

/** One network location (an smb:// URL or a UNC) in the wanted spelling, or
 *  unchanged when it has no form in that spelling (sftp://, POSIX). */
export function shareInFormat(value: string, format: "url" | "unc"): string {
  return formatShare(locationOf(value), format, "other") ?? value;
}

/** The library an item-detail record describes through its own fields
 *  (`library_share_prefix`, `library_share_unc`); its native path already
 *  rides `native_path`. */
export function itemPathLibrary(item: PathSubject | null | undefined): PathLibrary {
  return {
    share_prefix_effective: s(item?.library_share_prefix),
    share_unc_effective: s(item?.library_share_unc),
    native_prefix: null,
  };
}

/**
 * The path "Copy path" copies for `item`, or for `copy` (one of its other
 * copies) when given — the same string in a Search row, the detail pane and the
 * Copies list for the same file and format. `library` is the subject's library
 * (the copy's own library for a copy); `format` is the effective OS spelling
 * (`effectiveFormat(shareFormat.pref, detectedPlatform)`). Precedence:
 *   1. the item's own agent-hint / admin-mapping `share_url` (never a copy's),
 *      in the wanted spelling;
 *   2. the library share joined with rel_path, in the wanted spelling;
 *   3. a library-sourced `share_url` when the library is unknown;
 *   4. `native_path`, else native_prefix + rel_path (backend join);
 *   5. the container `path`, else the bare rel_path.
 * A spelling the location has no form for (UNC of an sftp:// share) falls back
 * to the other one, as formatShare does.
 */
export function resolveItemPath(
  item: PathSubject,
  copy: PathSubject | null | undefined,
  library: PathLibrary | null | undefined,
  format: "url" | "unc",
): string {
  const subject = copy ?? item;
  const rel = s(subject.rel_path) ?? "";
  const ownShare = copy ? null : s(item.share_url);
  const source = copy ? null : s(item.share_source);
  if (ownShare && source !== "library") return shareInFormat(ownShare, format);
  const libShare = formatShare(
    shareLocation(library?.share_prefix_effective, library?.share_unc_effective),
    format,
    "other",
  );
  if (libShare) return buildDisplayPath(libShare, rel);
  if (ownShare) return shareInFormat(ownShare, format);
  const native = s(subject.native_path);
  if (native) return native;
  const nativePrefix = s(library?.native_prefix);
  if (nativePrefix) return joinNative(nativePrefix, rel);
  return s(subject.path) ?? rel;
}

/** Whether the detail pane shows the item's own share_url row: only for a
 *  location the breadcrumb's library-share row cannot show (agent hint, admin
 *  mapping, or an unlabelled one). A library-sourced share_url is the same
 *  location as the breadcrumb's Open file / Copy path, so it is not repeated. */
export function showsItemShare(item: PathSubject | null | undefined): boolean {
  return !!s(item?.share_url) && item?.share_source !== "library";
}

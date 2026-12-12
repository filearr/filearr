// resolveItemPath(): the ONE "copy path" for an item or one of its copies (A24/A25,
// ruling 12). Search rows, the detail pane's Copy path and the Copies list all
// call it, so the same file under the same OS path format yields one string.
//
// Behaviour versus the three derivations it replaces (each old site's rule, and
// what changed):
//   - Search rows (SearchPage resolvePath): library share (formatted) >
//     native_prefix joined by buildDisplayPath > container path. Kept, except
//     that the native join now mirrors the backend (`_with_native_path`): the
//     separator is a backslash whenever the native prefix holds one, so a
//     drive-letter prefix `C:\Media` gives `C:\Media\tv\x.mkv`, not the old
//     `C:\Media/tv/x.mkv`, and the row equals the detail pane's native_path.
//   - Copies list (ItemDetail `c.native_path ?? c.path`): ignored the share and
//     the OS format. Now the copy's library share wins (formatted), then its
//     native_path, then its container path — the same rule as a Search row.
//   - Detail pane (Breadcrumbs fileCopyText + the verbatim item share_url row):
//     the item's agent-hint / admin-mapping share_url was shown and copied
//     verbatim (smb:// even for a Windows viewer). It still wins over the
//     library share (it is the more authoritative location), but now follows
//     the format: an smb:// URL becomes its UNC under "unc" and vice versa. A
//     share_url whose source is the library itself is the same location as the
//     library share, so the library share (joined exactly like a Search row)
//     is used; the raw share_url is only the fallback when no library is known.
// Known limit: search hits never carry share_url (the backend resolves it at
// display time only, share_resolution.py), so for an agent-hint / mapping item
// the Search row still shows the library-derived path.

import assert from "node:assert/strict";
import { test } from "node:test";

import { itemPathLibrary, joinNative, resolveItemPath, type PathLibrary } from "../src/lib/pathlinks.ts";
import { deriveUncFromUrl } from "../src/lib/osFormat.ts";

const FORMATS = ["url", "unc"] as const;

// Every library shape: share (none, SMB URL + UNC, UNC-only manual, POSIX,
// sftp with no UNC form) × native prefix (none, POSIX, drive letter, UNC).
const SHARES: Record<string, Pick<PathLibrary, "share_prefix_effective" | "share_unc_effective">> = {
  none: { share_prefix_effective: null, share_unc_effective: null },
  smb: { share_prefix_effective: "smb://nas/media", share_unc_effective: "\\\\nas\\media" },
  uncManual: { share_prefix_effective: "\\\\nas\\media", share_unc_effective: null },
  posix: { share_prefix_effective: "/Volumes/media", share_unc_effective: null },
  sftp: { share_prefix_effective: "sftp://nas/media", share_unc_effective: null },
};
const NATIVES: Record<string, string | null> = {
  none: null,
  posix: "/mnt/media",
  drive: "C:\\Media",
  unc: "\\\\nas\\native",
};

const REL = "tv/Show S01/e 1.mkv";
const PATH = "/data/media/tv/Show S01/e 1.mkv";

// Expected path for (share, native, format) when no item-level share_url wins.
function expected(share: string, native: string, fmt: "url" | "unc"): string {
  const s = SHARES[share];
  if (s.share_prefix_effective) {
    if (share === "smb") return fmt === "unc" ? "\\\\nas\\media\\tv\\Show S01\\e 1.mkv" : "smb://nas/media/tv/Show S01/e 1.mkv";
    if (share === "uncManual") return fmt === "unc" ? "\\\\nas\\media\\tv\\Show S01\\e 1.mkv" : "smb://nas/media/tv/Show S01/e 1.mkv";
    if (share === "posix") return "/Volumes/media/tv/Show S01/e 1.mkv";
    if (share === "sftp") return "sftp://nas/media/tv/Show S01/e 1.mkv";
  }
  if (native === "posix") return "/mnt/media/tv/Show S01/e 1.mkv";
  if (native === "drive") return "C:\\Media\\tv\\Show S01\\e 1.mkv";
  if (native === "unc") return "\\\\nas\\native\\tv\\Show S01\\e 1.mkv";
  return PATH;
}

// What the backend sends for the same file in each payload.
const lib = (share: string, native: string): PathLibrary => ({ ...SHARES[share], native_prefix: NATIVES[native] });
const hitFor = () => ({ library_id: "L", rel_path: REL, path: PATH });
function detailFor(share: string, native: string) {
  const s = SHARES[share];
  const n = NATIVES[native];
  return {
    library_id: "L",
    rel_path: REL,
    path: PATH,
    library_share_prefix: s.share_prefix_effective,
    library_share_unc: s.share_unc_effective,
    native_path: n ? joinNative(n, REL) : null,
    share_url: s.share_prefix_effective ? "(library-joined)" : null,
    share_source: s.share_prefix_effective ? "library" : null,
  };
}
function copyRowFor(native: string) {
  const n = NATIVES[native];
  return { id: "c", library_id: "L", rel_path: REL, path: PATH, native_path: n ? joinNative(n, REL) : null };
}

for (const share of Object.keys(SHARES)) {
  for (const native of Object.keys(NATIVES)) {
    for (const fmt of FORMATS) {
      test(`resolveItemPath: share=${share} native=${native} format=${fmt}`, () => {
        const want = expected(share, native, fmt);
        const L = lib(share, native);
        // Search row: the hit plus the library from /libraries.
        assert.equal(resolveItemPath(hitFor(), null, L, fmt), want, "search row");
        // Detail pane: the item record, its library read off its own fields.
        const d = detailFor(share, native);
        assert.equal(resolveItemPath(d, null, itemPathLibrary(d), fmt), want, "detail pane");
        // Copies list: the same file as a copy row of some other item, with the
        // copy's library from /libraries ...
        const other = { rel_path: "elsewhere.mkv", path: "/x/elsewhere.mkv", share_url: "smb://other/x", share_source: "agent_hint" };
        assert.equal(resolveItemPath(other, copyRowFor(native), L, fmt), want, "copies list");
      });
    }
  }
}

test("resolveItemPath: a copy with no known library falls back to native_path, then path", () => {
  const item = { rel_path: "a", path: "/a" };
  assert.equal(resolveItemPath(item, copyRowFor("drive"), null, "url"), "C:\\Media\\tv\\Show S01\\e 1.mkv");
  assert.equal(resolveItemPath(item, copyRowFor("none"), null, "unc"), PATH);
  assert.equal(resolveItemPath(item, { rel_path: "x/y" }, null, "url"), "x/y");
});

test("resolveItemPath: the item's agent-hint / mapping share_url wins and follows the format", () => {
  const L = lib("smb", "posix");
  const hint = { rel_path: REL, path: PATH, share_url: "smb://agent-host/share/e 1.mkv", share_source: "agent_hint" };
  assert.equal(resolveItemPath(hint, null, L, "url"), "smb://agent-host/share/e 1.mkv");
  assert.equal(resolveItemPath(hint, null, L, "unc"), "\\\\agent-host\\share\\e 1.mkv");
  const mapped = { rel_path: REL, path: PATH, share_url: "\\\\winbox\\d\\e 1.mkv", share_source: "mapping" };
  assert.equal(resolveItemPath(mapped, null, null, "unc"), "\\\\winbox\\d\\e 1.mkv");
  assert.equal(resolveItemPath(mapped, null, null, "url"), "smb://winbox/d/e 1.mkv");
  // No UNC form (sftp): the URL is kept under "unc" too.
  const sftp = { rel_path: REL, share_url: "sftp://h/x", share_source: "agent_hint" };
  assert.equal(resolveItemPath(sftp, null, null, "unc"), "sftp://h/x");
  // A copy never inherits the item's share_url.
  assert.equal(resolveItemPath(hint, { rel_path: "c", path: "/c" }, null, "url"), "/c");
});

test("resolveItemPath: a library-sourced share_url is used only when no library is known", () => {
  const item = { rel_path: REL, path: PATH, share_url: "smb://nas/media/tv/Show S01/e 1.mkv", share_source: "library" };
  assert.equal(resolveItemPath(item, null, null, "unc"), "\\\\nas\\media\\tv\\Show S01\\e 1.mkv");
  assert.equal(resolveItemPath(item, null, null, "url"), "smb://nas/media/tv/Show S01/e 1.mkv");
});

test("resolveItemPath: non-string fields are ignored", () => {
  assert.equal(resolveItemPath({ rel_path: 5, path: null, share_url: {} }, null, null, "url"), "");
});

test("joinNative mirrors the backend's native_prefix join", () => {
  assert.equal(joinNative("/mnt/media/", "a/b.txt"), "/mnt/media/a/b.txt");
  assert.equal(joinNative("C:\\Media\\", "a/b.txt"), "C:\\Media\\a\\b.txt");
  assert.equal(joinNative("\\\\nas\\x", "a"), "\\\\nas\\x\\a");
});

test("deriveUncFromUrl mirrors the backend's _derive_unc_from_url", () => {
  assert.equal(deriveUncFromUrl("smb://nas/media/a b"), "\\\\nas\\media\\a b");
  assert.equal(deriveUncFromUrl("SMB://nas"), "\\\\nas");
  assert.equal(deriveUncFromUrl("smb://user:pw@nas/m"), "\\\\nas\\m");
  assert.equal(deriveUncFromUrl("smb://nas:445/m"), null);
  assert.equal(deriveUncFromUrl("smb://[fe80::1]/m"), "\\\\fe80--1.ipv6-literal.net\\m");
  assert.equal(deriveUncFromUrl("smb://[fe80::1]:445/m"), null);
  assert.equal(deriveUncFromUrl("sftp://nas/m"), null);
  assert.equal(deriveUncFromUrl("smb:///m"), null);
  assert.equal(deriveUncFromUrl(null), null);
});

// Fix round: the item-level share row is shown only for a location the
// breadcrumb cannot show (agent hint / admin mapping), never twice.
import { showsItemShare } from "../src/lib/pathlinks.ts";

test("showsItemShare: agent hint and mapping only", () => {
  assert.equal(showsItemShare({ share_url: "smb://h/x", share_source: "agent_hint" }), true);
  assert.equal(showsItemShare({ share_url: "\\\\h\\x", share_source: "mapping" }), true);
  assert.equal(showsItemShare({ share_url: "smb://nas/media/a", share_source: "library" }), false);
  assert.equal(showsItemShare({ share_url: "", share_source: "agent_hint" }), false);
  assert.equal(showsItemShare({ share_url: null, share_source: null }), false);
  assert.equal(showsItemShare(null), false);
  // an unknown / missing source with a URL is still shown (never hide a location)
  assert.equal(showsItemShare({ share_url: "smb://h/x" }), true);
});

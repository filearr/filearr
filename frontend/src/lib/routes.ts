// UI-T12 — hash-route helpers for the in-page browse view. The browse route is
// `#/browse/<library_id>/<encoded rel path>` — the rel_path is URL-encoded as a
// SINGLE token (its own '/'s become %2F) so it never collides with the route's
// own path separators. Empty path = the library root.
export function browseHash(libraryId: string, path = ""): string {
  return `#/browse/${encodeURIComponent(libraryId)}/${encodeURIComponent(path)}`;
}

/** Parsed browse route, or null when the hash is not a browse route. */
export function parseBrowseHash(hash: string): { libraryId: string; path: string } | null {
  const prefix = "#/browse/";
  if (!hash.startsWith(prefix)) return null;
  const rest = hash.slice(prefix.length);
  const slash = rest.indexOf("/");
  const libRaw = slash === -1 ? rest : rest.slice(0, slash);
  const pathRaw = slash === -1 ? "" : rest.slice(slash + 1);
  let libraryId = "";
  let path = "";
  try {
    libraryId = decodeURIComponent(libRaw);
  } catch {
    libraryId = libRaw;
  }
  try {
    path = decodeURIComponent(pathRaw);
  } catch {
    path = "";
  }
  return { libraryId, path };
}

/** Navigate the app to the browse view for a folder (drives the hash router). */
export function gotoBrowse(libraryId: string, path = ""): void {
  location.hash = browseHash(libraryId, path);
}

// Shell routing (UI-T9) — hash-based so a refresh keeps the current tab and
// back/forward toggles between them. Lives here rather than in App.svelte so
// the mapping is unit-testable; it takes the hash as an argument to stay
// DOM-free.
export type Page =
  | "search"
  | "libraries"
  | "health"
  | "admin"
  | "jobs"
  | "alerts"
  | "browse"
  | "timeline"
  | "reports"
  | "agents"
  | "taxonomy"
  | "filter-builder"
  | "help"
  | "about"
  | "account"
  | "kit";

// Human label per page; `Record<Page, …>` makes a new Page without a label a
// type error. Doubles as the set of plain `#/<page>` routes.
const PAGE_LABELS: Record<Page, string> = {
  search: "Search",
  libraries: "Libraries",
  // What needs attention across the whole installation.
  health: "Health",
  admin: "Admin",
  jobs: "Jobs",
  alerts: "Alerts",
  browse: "Browse",
  timeline: "Timeline",
  reports: "Reports",
  agents: "Agents",
  taxonomy: "Taxonomy",
  "filter-builder": "Filter builder",
  help: "Help",
  // #/about — the running build stack (versions of everything). Footer-linked
  // rather than a nav tab: it is a reference surface, not a daily workflow.
  about: "About",
  // #/account — self-service profile/password/preferences (header badge link).
  account: "Account",
  // #/kit — UI-kit development gallery. URL only: deliberately absent from the
  // nav and footer, it is an acceptance surface rather than a user feature.
  kit: "UI kit",
};

// P9 sub-routes: `#/<page>/<sub>`. Each listed page has its own sections, in
// nav order; the first one the principal may open (access.ts
// `firstAllowedSub`) is the default. Pages absent here take no sub segment.
export type AdminSub = "users" | "roles" | "access" | "keys" | "auth" | "sessions" | "audit" | "fields" | "presets" | "imports";
export type JobsSub = "queues" | "maintenance" | "backups" | "system";
export type AgentsSub = "fleet" | "enroll" | "groups" | "rollouts";
export type Sub = AdminSub | JobsSub | AgentsSub;
/** "page/sub" key of every section, e.g. "admin/users". */
export type SubKey = `admin/${AdminSub}` | `jobs/${JobsSub}` | `agents/${AgentsSub}`;

export const SUBROUTES: Partial<Record<Page, readonly Sub[]>> = {
  admin: ["users", "roles", "access", "keys", "auth", "sessions", "audit", "fields", "presets", "imports"],
  jobs: ["queues", "maintenance", "backups", "system"],
  agents: ["fleet", "enroll", "groups", "rollouts"],
} satisfies { admin: readonly AdminSub[]; jobs: readonly JobsSub[]; agents: readonly AgentsSub[] };

// Sub names are unique across pages, so one flat label table covers them all;
// `Record<Sub, …>` makes a new Sub without a label a type error.
export const SUB_LABELS: Record<Sub, string> = {
  users: "Users",
  roles: "Roles",
  access: "Access",
  keys: "Keys",
  auth: "Sign-in",
  sessions: "Sessions",
  audit: "Audit",
  fields: "Custom fields",
  presets: "Presets",
  imports: "Imports",
  queues: "Queues",
  maintenance: "Maintenance",
  backups: "Backups",
  system: "System",
  fleet: "Fleet",
  enroll: "Enrollment",
  groups: "Groups",
  rollouts: "Rollouts",
};

/** Is `sub` one of `page`'s sub-routes? (False for pages without subs.) */
export function isSubOf(page: Page, sub: string): sub is Sub {
  return (SUBROUTES[page] as readonly string[] | undefined)?.includes(sub) ?? false;
}

/** Canonical hash of a page section, e.g. "#/admin/users". */
export function subHash(page: Page, sub: Sub): string {
  return `#/${page}/${sub}`;
}

/** The `?query` part of a hash ("" when there is none), so a rewrite of the
 *  route can carry it over unchanged. Not for browse hashes, whose encoded
 *  path may hold its own "?". */
export function hashQuery(hash: string): string {
  const i = hash.indexOf("?");
  return i === -1 ? "" : hash.slice(i);
}

function decodeSegment(raw: string): string | null {
  try {
    return decodeURIComponent(raw);
  } catch {
    return null;
  }
}

export type Route = { page: Page; sub: Sub | ""; browseLib: string; browsePath: string };

/** Resolve a location hash to the page (and browse target or sub) it shows.
 *  Empty or unknown hashes fall back to search. `#/browse` alone (no library)
 *  is not a browse route — browse is only reachable with a library id.
 *  A sub-routed page with no sub, or one it does not have, keeps the page with
 *  `sub: ""`; App then picks the default sub for the principal. Any other page
 *  with an extra segment is an unknown route. */
export function routeFromHash(hash: string): Route {
  const browse = parseBrowseHash(hash);
  if (browse) return { page: "browse", sub: "", browseLib: browse.libraryId, browsePath: browse.path };
  // A query string (`#/admin?tab=x`, `#/search?q=…`) is not part of the route.
  const path = hash.startsWith("#/") ? hash.slice(2).split("?", 1)[0] : "";
  const segments = path.split("/");
  const name = decodeSegment(segments[0]) ?? "";
  const known = name !== "browse" && Object.hasOwn(PAGE_LABELS, name);
  const page = known ? (name as Page) : "search";
  if (!known) return { page, sub: "", browseLib: "", browsePath: "" };
  if (SUBROUTES[page] === undefined) {
    const p: Page = segments.length === 1 ? page : "search";
    return { page: p, sub: "", browseLib: "", browsePath: "" };
  }
  const subName = segments.length === 2 ? decodeSegment(segments[1]) : null;
  const sub = subName !== null && isSubOf(page, subName) ? subName : "";
  return { page, sub, browseLib: "", browsePath: "" };
}

/** `document.title` for a page, e.g. "Filter builder · Filearr", or with a
 *  section, "Users · Admin · Filearr". */
export function pageTitle(page: Page, sub?: Sub | ""): string {
  const base = `${PAGE_LABELS[page]} · Filearr`;
  return sub ? `${SUB_LABELS[sub]} · ${base}` : base;
}

/** The section last shown, and the hash navigation that showed it (App bumps
 *  `nav` on every hashchange). */
export type SubSeen = { page: Page; sub: Sub; nav: number };

/** Whether a change of the shown section announces it and moves focus to its
 *  heading. Only a hash navigation within the same page does: the first
 *  section of a page belongs to the page change, and a section that changes
 *  because the principal changed (re-probe, role change) with no navigation
 *  is not something the person did. `seen` is what to remember for next time;
 *  no section, or an app not ready (still probing, or behind the wall),
 *  forgets it so the next one shown counts as the first. */
export function subChange(
  prev: SubSeen | null,
  next: { page: Page; sub: Sub | null; nav: number },
  ready: boolean,
): { seen: SubSeen | null; announce: boolean } {
  if (next.sub === null || !ready) return { seen: null, announce: false };
  const announce = prev !== null && prev.page === next.page && prev.sub !== next.sub && prev.nav !== next.nav;
  return { seen: { page: next.page, sub: next.sub, nav: next.nav }, announce };
}

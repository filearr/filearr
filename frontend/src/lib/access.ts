// Role gating (P8 I2). ONE table says which capability each admin-only page
// and panel needs; the nav (App.svelte), the pages and the panels all read it,
// so a control that can only 403 for the signed-in role is never drawn.
//
// The server stays the authority (every route has its own `require_scope`);
// this only stops the UI offering what the server will refuse. Keep the table
// in step with the backend scope of the routes each entry calls.
//
//   "admin"          the admin scope. Auth disabled (FILEARR_AUTH_ENABLED=false,
//                    `me` is null) counts: the server lets everything through.
//   "write"          the write scope (admin implies it). Auth disabled counts.
//   "session-admin"  an admin SESSION. Meaningless with auth off (users, roles,
//                    keys, sessions, audit have nothing to manage), so auth
//                    disabled does NOT satisfy it.
import { canWrite, isAdminPrincipal, type AuthPrincipal } from "./api.ts";
import { SUBROUTES, isSubOf, type Page, type Sub, type SubKey } from "./routes.ts";

export type Capability = "admin" | "write" | "session-admin";

export const PAGE_ACCESS: Partial<Record<Page, Capability>> = {
  admin: "admin", // every panel on it calls /rbac, /audit, /auth/*, keys: admin
  health: "admin", // GET /system/health-checks names machines, paths and errors
  agents: "admin", // GET /agents (list), fleet commands, rollouts: admin
};

export const PANEL_ACCESS = {
  // Admin page
  rbac: "admin", // /rbac/*
  llmKeys: "admin", // LLM facade keys
  roles: "session-admin",
  apiKeys: "session-admin",
  serviceAccounts: "session-admin",
  users: "session-admin",
  authProviders: "session-admin",
  sessionsAdmin: "session-admin",
  audit: "session-admin",
  // Libraries page: GET /custom-fields is `read`, the writes are admin, and
  // the panel exists to write.
  customFields: "admin",
  presets: "admin",
  // Libraries page: scan, stop, retry, re-hash and Diagnose are `write`; adding,
  // editing and deleting a library and force-clearing a scan are admin.
  libraryScan: "write",
  libraryManage: "admin",
  importConnections: "admin", // /import-connections
  // Jobs page
  updates: "admin", // update-check
  logs: "admin", // /system/logs
  backups: "admin", // GET /system/backups, POST /system/backup
  // Operator controls: run now / edit schedule (/system/maintenance/{key}
  // [/run]), queue priority (/system/jobs/priority), reap, clear failed and
  // maintenance mode. The read-only tables around them stay for everyone.
  jobControls: "admin",
  // Alerts page: /alert-channels* and /alert-rules* are admin; the events
  // list and its summary (/alert-events*) are read and stay for everyone.
  alertConfig: "admin",
  // Search page: the alert of a saved search names files from every library.
  savedSearchAlerts: "admin",
  // Reports page: creating, editing, toggling and deleting a report schedule
  // is `write` (/report-schedules); its channel picker needs `alertConfig`.
  reportSchedulesEdit: "write",
} as const satisfies Record<string, Capability>;

export type PanelKey = keyof typeof PANEL_ACCESS;

export function hasCapability(
  cap: Capability,
  me: AuthPrincipal | null | undefined,
  authDisabled = false,
): boolean {
  if (isAdminPrincipal(me)) return true;
  if (cap === "write") return authDisabled || canWrite(me);
  return cap === "admin" && authDisabled;
}

/** May this principal open the page? Pages absent from the table are open. */
export function canOpenPage(page: Page, me: AuthPrincipal | null | undefined, authDisabled = false): boolean {
  const cap = PAGE_ACCESS[page];
  return cap === undefined || hasCapability(cap, me, authDisabled);
}

/** May this principal see the panel (and so trigger its API calls)? */
export function canSeePanel(panel: PanelKey, me: AuthPrincipal | null | undefined, authDisabled = false): boolean {
  return hasCapability(PANEL_ACCESS[panel], me, authDisabled);
}

// P9 sub-routes reuse the panel table: a sub is listed when ANY of the panels
// it mounts is visible, and `null` means it is open to whoever may open the
// page. Keyed "page/sub"; `Record<SubKey, …>` makes a sub without an entry a
// type error.
export const SUB_PANEL: Record<SubKey, readonly PanelKey[] | null> = {
  "admin/users": ["users"],
  "admin/roles": ["roles"],
  "admin/access": ["rbac"],
  "admin/keys": ["llmKeys", "apiKeys", "serviceAccounts"],
  "admin/auth": ["authProviders"],
  "admin/sessions": ["sessionsAdmin"],
  "admin/audit": ["audit"],
  "admin/fields": ["customFields"],
  "admin/presets": ["presets"],
  "admin/imports": ["importConnections"],
  "jobs/queues": null,
  // Maintenance tables are read for everyone; its run/edit controls stay
  // behind `jobControls` inside the section.
  "jobs/maintenance": null,
  "jobs/backups": ["backups"],
  "jobs/system": null, // features for all; updates/logs gate themselves
  "agents/fleet": null, // the page itself is admin-only (PAGE_ACCESS)
  "agents/enroll": null,
  "agents/groups": null,
  "agents/rollouts": null,
};

/** May this principal open `page`'s section `sub`? False for an unknown sub
 *  and for a page without sub-routes. */
export function canOpenSub(page: Page, sub: string, me: AuthPrincipal | null | undefined, authDisabled = false): boolean {
  if (!isSubOf(page, sub) || !canOpenPage(page, me, authDisabled)) return false;
  const panels = SUB_PANEL[`${page}/${sub}` as SubKey];
  if (panels === undefined) return false; // fail closed on a page/sub mismatch
  return panels === null || panels.some((k) => canSeePanel(k, me, authDisabled));
}

/** The sections of `page` this principal may open, in nav order. */
export function allowedSubs(page: Page, me: AuthPrincipal | null | undefined, authDisabled = false): Sub[] {
  return (SUBROUTES[page] ?? []).filter((s) => canOpenSub(page, s, me, authDisabled));
}

/** The default section: the first one the principal may open, or null when
 *  there is none (App then shows NEEDS_ADMIN_MESSAGE). */
export function firstAllowedSub(page: Page, me: AuthPrincipal | null | undefined, authDisabled = false): Sub | null {
  return allowedSubs(page, me, authDisabled)[0] ?? null;
}

/** The StateBlock text for a page the role may not open. */
export const NEEDS_ADMIN_MESSAGE = "This page needs the admin role. Ask an administrator for access.";

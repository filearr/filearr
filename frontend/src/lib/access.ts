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
import type { Page } from "./routes.ts";

export type Capability = "admin" | "write" | "session-admin";

export const PAGE_ACCESS: Partial<Record<Page, Capability>> = {
  admin: "admin", // every panel on it calls /rbac, /audit, /auth/*, keys: admin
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

/** The StateBlock text for a page the role may not open. */
export const NEEDS_ADMIN_MESSAGE = "This page needs the admin role. Ask an administrator for access.";

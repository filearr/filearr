// The role form's draft → API body (P8 I8, M11). DOM-free, Node-tested
// (tests/rolePayload.node.test.ts).
//
// * "Clone permissions from" copies the source role into the draft on the
//   client; the body then carries the edited scopes/actions explicitly and
//   never `clone_from`, so what is on screen is what gets stored.
// * A new role starts from the API's default ceiling. The compare meta does not
//   publish it, so DEFAULT_CEILING mirrors RoleCreateIn.ceiling_actions'
//   default_factory in backend/filearr/api/roles.py — keep them together.
// * Edit sends only the fields that changed (P8 changed-fields PATCH).
// * An empty ceiling is a warning, not a block (the admin scope bypasses it).

import type { RoleDef } from "./api";
import { ApiError, errorMessage } from "./apiErrors.ts";
import { expand, type Scope } from "./keyScopes.ts";

export const DEFAULT_CEILING: readonly string[] = ["search_metadata", "search_content"];

export interface RoleDraft {
  name: string;
  displayName: string;
  description: string;
  scopes: Scope[];
  actions: string[];
}

export type RoleField = "name" | "display_name" | "description" | "scopes" | "ceiling_actions";
export type RoleFieldErrors = Partial<Record<RoleField, string>>;

export function newRoleDraft(): RoleDraft {
  return { name: "", displayName: "", description: "", scopes: ["read"], actions: [...DEFAULT_CEILING] };
}

export function draftFromRole(r: RoleDef): RoleDraft {
  return {
    name: r.name,
    displayName: r.display_name ?? "",
    description: r.description ?? "",
    scopes: expand(r.scopes),
    actions: [...r.ceiling_actions],
  };
}

/** Copy a role's permissions into the draft (a blank description too). */
export function cloneInto(d: RoleDraft, src: RoleDef): RoleDraft {
  return {
    ...d,
    scopes: expand(src.scopes),
    actions: [...src.ceiling_actions],
    description: d.description.trim() ? d.description : src.description,
  };
}

const sortedSet = (xs: readonly string[]) => [...new Set(xs)].sort();
const sameSet = (a: readonly string[], b: readonly string[]) =>
  JSON.stringify(sortedSet(a)) === JSON.stringify(sortedSet(b));

export function buildRoleCreate(d: RoleDraft): {
  name: string;
  display_name: string;
  description: string;
  scopes: Scope[];
  ceiling_actions: string[];
} {
  return {
    name: d.name.trim().toLowerCase(),
    display_name: d.displayName.trim(),
    description: d.description.trim(),
    scopes: expand(d.scopes),
    ceiling_actions: sortedSet(d.actions),
  };
}

/** Only the changed fields; `{}` means nothing to save. */
export function buildRolePatch(
  r: RoleDef,
  d: RoleDraft,
): { display_name?: string; description?: string; scopes?: Scope[]; ceiling_actions?: string[] } {
  const out: ReturnType<typeof buildRolePatch> = {};
  const display = d.displayName.trim();
  if (display !== (r.display_name ?? "").trim()) out.display_name = display;
  const desc = d.description.trim();
  if (desc !== (r.description ?? "").trim()) out.description = desc;
  const scopes = expand(d.scopes);
  if (!sameSet(scopes, expand(r.scopes))) out.scopes = scopes;
  if (!sameSet(d.actions, r.ceiling_actions)) out.ceiling_actions = sortedSet(d.actions);
  return out;
}

/** Shown beside the ceiling when it is empty and actually consulted. */
export function ceilingWarning(d: RoleDraft): string {
  if (d.actions.length > 0 || expand(d.scopes).includes("admin")) return "";
  return "No actions in the ceiling: a path grant can hand this role nothing, so a path-scoped user on it sees nothing.";
}

/** Shown at the top of the form when editing a builtin role (M11). */
export function builtinEditWarning(r: RoleDef): string {
  if (!r.builtin) return "";
  const n = r.users;
  return `This is a builtin role: saving changes access for everyone on it (${n} user${n === 1 ? "" : "s"}).`;
}

const ROLE_FIELDS = new Set<RoleField>(["name", "display_name", "description", "scopes", "ceiling_actions"]);

/** A failed create/save → field errors (409 duplicate name, 422 name rule or
 *  pydantic loc) or a banner sentence. A structured `{code, message}` 409
 *  (e.g. `last_admin`) is always a banner. */
export function roleServerErrors(e: unknown): { fields: RoleFieldErrors; message: string | null } {
  const fields: RoleFieldErrors = {};
  if (e instanceof ApiError && typeof e.detail === "string" && e.detail.trim()) {
    const text = e.detail.trim();
    if ((e.status === 409 && /already exists/.test(text)) || (e.status === 422 && /^role name/.test(text))) {
      fields.name = text;
      return { fields, message: null };
    }
  }
  if (e instanceof ApiError && e.status === 422 && Array.isArray(e.detail)) {
    let unmapped = 0;
    for (const item of e.detail as unknown[]) {
      const { loc, msg } = (item && typeof item === "object" ? item : {}) as { loc?: unknown; msg?: unknown };
      const parts = Array.isArray(loc) ? loc.map(String) : [];
      const field = [...parts].reverse().find((p): p is RoleField => ROLE_FIELDS.has(p as RoleField));
      const text = typeof msg === "string" ? msg.replace(/^Value error, /, "") : "";
      if (field && text) fields[field] = fields[field] ? `${fields[field]}; ${text}` : text;
      else unmapped++;
    }
    return { fields, message: unmapped ? errorMessage(e, { verb: "save this role" }) : null };
  }
  return { fields, message: errorMessage(e, { verb: "save this role" }) };
}
